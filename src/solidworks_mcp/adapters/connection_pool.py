"""Connection pool adapter for managing multiple SolidWorks connections.

Provides connection pooling capabilities to allow parallel SolidWorks operations when
multiple instances are available.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, TypeVar, cast

from loguru import logger

from .base import (
    AdapterHealth,
    AdapterResult,
    AdapterResultStatus,
    ExtrusionParameters,
    HelixParameters,
    LoftParameters,
    MassProperties,
    RevolveParameters,
    SolidWorksAdapter,
    SolidWorksFeature,
    SolidWorksModel,
    SweepParameters,
    configurations_kwargs,
    open_extras,
)

T = TypeVar("T")


class ConnectionPoolAdapter(SolidWorksAdapter):
    """Connection pool wrapper for SolidWorks adapters.

    Args:
        adapter_factory (Callable[[], SolidWorksAdapter] | None): Factory callable used to
                                                                  create adapter instances.
                                                                  Defaults to None.
        pool_size (int): Number of adapters to maintain in the pool. Defaults to 3.
        max_retries (int): Maximum number of retry attempts. Defaults to 3.
        create_connection (Callable[[], SolidWorksAdapter] | None): Factory callable used to
                                                                    create a connection.
                                                                    Defaults to None.
        max_size (int | None): Maximum number of items allowed in the pool. Defaults to
                               None.
        timeout (float | None): Maximum time to wait in seconds. Defaults to None.
        config (dict[str, object] | None): Configuration values for the operation. Defaults
                                           to None.

    Attributes:
        _lock (Any): The lock value.
        adapter_factory (Any): The adapter factory value.
        max_retries (Any): The max retries value.
        pool_initialized (Any): The pool initialized value.
        pool_size (Any): The pool size value.
        timeout (Any): The timeout value.
    """

    def __init__(
        self,
        adapter_factory: Callable[[], SolidWorksAdapter] | None = None,
        pool_size: int = 3,
        max_retries: int = 3,
        create_connection: Callable[[], SolidWorksAdapter] | None = None,
        max_size: int | None = None,
        timeout: float | None = None,
        config: dict[str, object] | None = None,
    ) -> None:
        """Initialize the connection pool adapter.

        Args:
            adapter_factory (Callable[[], SolidWorksAdapter] | None): Factory callable used to
                                                                      create adapter instances.
                                                                      Defaults to None.
            pool_size (int): Number of adapters to maintain in the pool. Defaults to 3.
            max_retries (int): Maximum number of retry attempts. Defaults to 3.
            create_connection (Callable[[], SolidWorksAdapter] | None): Factory callable used to
                                                                        create a connection.
                                                                        Defaults to None.
            max_size (int | None): Maximum number of items allowed in the pool. Defaults to
                                   None.
            timeout (float | None): Maximum time to wait in seconds. Defaults to None.
            config (dict[str, object] | None): Configuration values for the operation. Defaults
                                               to None.

        Returns:
            None: None.
        """
        if adapter_factory is None and create_connection is not None:
            adapter_factory = create_connection
        if max_size is not None:
            pool_size = max_size
        if adapter_factory is None:
            from .mock_adapter import MockSolidWorksAdapter

            def adapter_factory() -> MockSolidWorksAdapter:
                """Provide adapter factory support for the connection pool adapter.

                Returns:
                    MockSolidWorksAdapter: The result produced by the operation.
                """

                return MockSolidWorksAdapter(config or {})

        super().__init__(config)
        self.adapter_factory = adapter_factory
        self.pool_size = pool_size
        self.max_retries = max_retries

        self.pool: list[SolidWorksAdapter] = []
        self.available_adapters: asyncio.Queue[SolidWorksAdapter] = asyncio.Queue()
        self.pool_initialized = False
        self._lock = asyncio.Lock()
        self.timeout = timeout if timeout is not None else 30.0

    async def _attempt_async(
        self, operation: Callable[[], Awaitable[T]], default: T | None = None
    ) -> T | None:
        """Run an async operation and return default on failure.

        Args:
            operation (Callable[[], Awaitable[T]]): Callable object executed by the helper.
            default (T | None): Fallback value returned when the operation fails. Defaults to
                                None.

        Returns:
            T | None: The result produced by the operation.
        """
        try:
            return await operation()
        except Exception:
            return default

    async def _attempt_async_with_error(
        self, operation: Callable[[], Awaitable[T]]
    ) -> tuple[T | None, Exception | None]:
        """Run an async operation and return (result, error).

        Args:
            operation (Callable[[], Awaitable[T]]): Callable object executed by the helper.

        Returns:
            tuple[T | None, Exception | None]: A tuple containing the resulting values.
        """
        try:
            return await operation(), None
        except Exception as exc:
            return None, exc

    def _attempt_sync(
        self, operation: Callable[[], T], default: T | None = None
    ) -> T | None:
        """Run a sync operation and return default on failure.

        Args:
            operation (Callable[[], T]): Callable object executed by the helper.
            default (T | None): Fallback value returned when the operation fails. Defaults to
                                None.

        Returns:
            T | None: The result produced by the operation.
        """
        try:
            return operation()
        except Exception:
            return default

    async def _invoke_with_optional_args(
        self,
        adapter: SolidWorksAdapter,
        method_name: str,
        *args: object,
    ) -> object:
        """Invoke adapter method with args, retrying without args on signature mismatch.

        Args:
            adapter (SolidWorksAdapter): Adapter instance used for the operation.
            method_name (str): Name of the method to invoke.
            *args (object): Additional positional arguments forwarded to the call.

        Returns:
            object: The result produced by the operation.
        """
        method = getattr(adapter, method_name)
        try:
            return await method(*args)
        except TypeError:
            return await method()

    async def _replace_failed_adapter(self) -> Exception | None:
        """Create, connect, and return a replacement adapter.

        Returns None on success, or the captured exception on failure.

        Returns:
            Exception | None: The result produced by the operation.
        """
        try:
            new_adapter = self.adapter_factory()
            await new_adapter.connect()
            await self._return_adapter(new_adapter)
            return None
        except Exception as exc:
            return exc

    @property
    def size(self) -> int:
        """Provide size support for the connection pool adapter.

        Returns:
            int: The computed numeric result.
        """
        return len(self.pool)

    @property
    def active_connections(self) -> int:
        """Provide active connections support for the connection pool adapter.

        Returns:
            int: The computed numeric result.
        """
        return max(0, len(self.pool) - self.available_adapters.qsize())

    async def acquire(self) -> SolidWorksAdapter:
        """Provide acquire support for the connection pool adapter.

        Returns:
            SolidWorksAdapter: The result produced by the operation.
        """
        return await self._get_adapter(timeout=self.timeout)

    async def release(self, adapter: SolidWorksAdapter) -> None:
        """Provide release support for the connection pool adapter.

        Args:
            adapter (SolidWorksAdapter): Adapter instance used for the operation.

        Returns:
            None: None.
        """
        await self._return_adapter(adapter)

    async def cleanup(self) -> None:
        """Provide cleanup support for the connection pool adapter.

        Returns:
            None: None.
        """
        await self.disconnect()

    async def _initialize_pool(self) -> None:
        """Initialize the connection pool.

        Returns:
            None: None.
        """
        if self.pool_initialized:
            return

        async with self._lock:
            if self.pool_initialized:
                return  # type: ignore[unreachable]  # double-check locking pattern

            logger.info(f"Initializing connection pool with {self.pool_size} adapters")

            for i in range(self.pool_size):
                try:
                    adapter = self.adapter_factory()
                    await adapter.connect()
                    self.pool.append(adapter)
                    await self.available_adapters.put(adapter)
                    logger.debug(f"Initialized adapter {i + 1}/{self.pool_size}")
                except Exception as e:
                    logger.warning(f"Failed to initialize adapter {i + 1}: {e}")

            self.pool_initialized = True
            logger.info(f"Connection pool initialized with {len(self.pool)} adapters")

    async def _get_adapter(self, timeout: float = 30.0) -> SolidWorksAdapter:
        """Get an available adapter from the pool.

        Args:
            timeout (float): Maximum time to wait in seconds. Defaults to 30.0.

        Returns:
            SolidWorksAdapter: The result produced by the operation.

        Raises:
            Exception: If the operation cannot be completed.
        """
        await self._initialize_pool()

        try:
            adapter = await asyncio.wait_for(
                self.available_adapters.get(), timeout=timeout
            )
            return adapter
        except TimeoutError as err:
            raise Exception(f"No adapter available within {timeout} seconds") from err

    async def _return_adapter(self, adapter: SolidWorksAdapter) -> None:
        """Return an adapter to the pool.

        Args:
            adapter (SolidWorksAdapter): Adapter instance used for the operation.

        Returns:
            None: None.
        """
        await self.available_adapters.put(adapter)

    async def _execute_with_pool(
        self,
        operation_name: str,
        operation: Callable[[SolidWorksAdapter], Awaitable[AdapterResult[T]]],
    ) -> AdapterResult[T]:
        """Build internal execute with pool.

        Args:
            operation_name (str): The operation name value.
            operation (Callable[[SolidWorksAdapter], Awaitable[AdapterResult[T]]]): Callable
                                                                                    object
                                                                                    executed by
                                                                                    the helper.

        Returns:
            AdapterResult[T]: The result produced by the operation.
        """
        retries = 0
        last_error = None

        while retries <= self.max_retries:
            adapter = None
            try:
                adapter = await self._get_adapter()
                result = await operation(adapter)

                # Return adapter to pool
                await self._return_adapter(adapter)

                return result

            except Exception as e:
                last_error = e
                retries += 1

                logger.warning(
                    f"Operation {operation_name} failed (attempt {retries}): {e}"
                )

                if adapter:
                    # Don't return failed adapter to pool, create a new one
                    from .base import SolidWorksAdapter

                    typed_adapter: SolidWorksAdapter = adapter
                    await self._attempt_async(lambda a=typed_adapter: a.disconnect())  # type: ignore[misc]

                    replacement_error = await self._attempt_async(
                        self._replace_failed_adapter
                    )
                    if replacement_error is not None:
                        logger.error(
                            f"Failed to create replacement adapter: {replacement_error}"
                        )

                if retries <= self.max_retries:
                    await asyncio.sleep(1.0 * retries)  # Exponential backoff

        # All retries exhausted
        return AdapterResult(
            status=AdapterResultStatus.ERROR,
            error=f"Operation {operation_name} failed after {self.max_retries} retries: {last_error}",
        )

    async def reset_circuit_breakers(
        self, operation: str | None = None
    ) -> AdapterResult[dict[str, list[str]]]:
        """Reset the circuit breakers of the pooled adapters.

        Every slot may hold the same breaker-wrapped adapter, so each one is
        reset once.

        Args:
            operation: The operation to reset; ``None`` resets every one.

        Returns:
            AdapterResult[dict[str, list[str]]]: ``reset``, the operations that were open.
        """
        was_open: set[str] = set()
        unique = {id(adapter): adapter for adapter in self.pool}
        for adapter in unique.values():
            reset = getattr(adapter, "reset_circuit_breakers", None)
            if reset is not None:
                result = await reset(operation)
                was_open.update((result.data or {}).get("reset", []))
        return AdapterResult(
            status=AdapterResultStatus.SUCCESS, data={"reset": sorted(was_open)}
        )

    async def set_window_state(self, state: str) -> AdapterResult[dict[str, Any]]:
        """Minimize or restore SolidWorks through a pooled adapter.

        Args:
            state: ``minimize`` or ``restore``.

        Returns:
            AdapterResult[dict[str, Any]]: ``window_state`` afterwards.
        """
        return await self._execute_with_pool(
            "set_window_state", lambda adapter: adapter.set_window_state(state)
        )

    # Adapter interface implementation

    async def connect(self) -> None:
        """Initialize the connection pool.

        Returns:
            None: None.
        """
        await self._initialize_pool()

    async def disconnect(self) -> None:
        """Disconnect all adapters in the pool.

        Returns:
            None: None.
        """
        for adapter in self.pool:
            from .base import SolidWorksAdapter

            typed_adapter: SolidWorksAdapter = adapter
            _, error = await self._attempt_async_with_error(
                lambda a=typed_adapter: a.disconnect()  # type: ignore[misc]
            )
            if error is not None:
                logger.warning(f"Error disconnecting adapter: {error}")

        self.pool.clear()

        # Clear the queue
        while not self.available_adapters.empty():
            try:
                self.available_adapters.get_nowait()
            except asyncio.QueueEmpty:
                break

        self.pool_initialized = False

    def is_connected(self) -> bool:
        """Check if pool is initialized.

        Returns:
            bool: True if connected, otherwise False.
        """
        return self.pool_initialized and len(self.pool) > 0

    async def health_check(self) -> AdapterHealth:
        """Get health status of the connection pool.

        Returns:
            AdapterHealth: The result produced by the operation.
        """
        healthy_count = 0
        total_response_time = 0

        if not self.pool_initialized:
            return AdapterHealth(
                healthy=False,
                last_check=datetime.now(),
                error_count=0,
                success_count=0,
                average_response_time=0,
                connection_status="pool_not_initialized",
                metrics={
                    "pool_size": 0,
                    "available_adapters": 0,
                    "healthy_adapters": 0,
                },
            )

        # Check health of all adapters
        for adapter in self.pool:
            from .base import SolidWorksAdapter

            typed_adapter: SolidWorksAdapter = adapter
            health = await self._attempt_async(lambda a=typed_adapter: a.health_check())  # type: ignore[misc]
            if not health:
                continue
            if health.healthy:
                healthy_count += 1
            total_response_time += health.average_response_time

        avg_response_time = total_response_time / len(self.pool) if self.pool else 0

        return AdapterHealth(
            healthy=healthy_count > 0,
            last_check=datetime.now(),
            error_count=len(self.pool) - healthy_count,
            success_count=healthy_count,
            average_response_time=avg_response_time,
            connection_status="pooled",
            metrics={
                "pool_size": len(self.pool),
                "available_adapters": self.available_adapters.qsize(),
                "healthy_adapters": healthy_count,
            },
        )

    # Model operations

    async def open_model(
        self,
        file_path: str,
        *,
        list_documents: bool = False,
        summarize: bool = False,
        missing_references: str | None = None,
    ) -> AdapterResult[SolidWorksModel]:
        """Open model using pool.

        Args:
            file_path (str): Path to the target file.
            list_documents (bool): See ``SolidWorksAdapter.open_model``;
                passed on only when set.
            summarize (bool): The same.
            missing_references (str | None): The same.

        Returns:
            AdapterResult[SolidWorksModel]: The result produced by the operation.
        """
        extras = open_extras(list_documents, summarize, missing_references)
        return await self._execute_with_pool(
            "open_model", lambda adapter: adapter.open_model(file_path, **extras)
        )

    async def open_model_read_only(
        self,
        file_path: str,
        *,
        list_documents: bool = False,
        summarize: bool = False,
        missing_references: str | None = None,
    ) -> AdapterResult[SolidWorksModel]:
        """Open a model read-only using pool."""
        extras = open_extras(list_documents, summarize, missing_references)
        return await self._execute_with_pool(
            "open_model_read_only",
            lambda adapter: adapter.open_model_read_only(file_path, **extras),
        )

    async def get_feature_definition(self, name: str) -> AdapterResult[dict[str, Any]]:
        """Read a feature's parameters using pool."""
        return await self._execute_with_pool(
            "get_feature_definition",
            lambda adapter: adapter.get_feature_definition(name),
        )

    async def get_sketch(
        self, name: str, detail: str = "full"
    ) -> AdapterResult[dict[str, Any]]:
        """Read a sketch using pool."""
        return await self._execute_with_pool(
            "get_sketch", lambda adapter: adapter.get_sketch(name, detail)
        )

    async def list_references(
        self, file_path: str, traverse: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """List a file's references using pool."""
        return await self._execute_with_pool(
            "list_references",
            lambda adapter: adapter.list_references(file_path, traverse),
        )

    async def move_document(
        self,
        source: str,
        destination: str,
        referencing: list[str] | None = None,
        search_folders: list[str] | None = None,
        dry_run: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Move a SolidWorks file using pool."""
        return await self._execute_with_pool(
            "move_document",
            lambda adapter: adapter.move_document(
                source, destination, referencing, search_folders, dry_run
            ),
        )

    async def close_model(
        self,
        save: bool = False,
        overwrite_modified_references: bool = False,
        *,
        list_documents: bool = False,
        list_used: bool = False,
    ) -> AdapterResult[Any]:
        """Close model using pool.

        Args:
            save (bool): The save value. Defaults to False.
            overwrite_modified_references (bool): See ``SolidWorksAdapter.close_model``.
            list_documents (bool): See ``SolidWorksAdapter.close_model``;
                passed on only when set.
            list_used (bool): The same, for ``metadata["used_documents"]``.

        Returns:
            AdapterResult[Any]: The result produced by the operation.
        """
        extras = {
            name: True
            for name, wanted in (
                ("list_documents", list_documents),
                ("list_used", list_used),
            )
            if wanted
        }
        return await self._execute_with_pool(
            "close_model",
            lambda adapter: adapter.close_model(
                save, overwrite_modified_references, **extras
            ),
        )

    async def save_file(
        self,
        file_path: str | None = None,
        overwrite_modified_references: bool = False,
        *,
        list_documents: bool = False,
    ) -> AdapterResult[Any]:
        """Save model using pool.

        Args:
            file_path (str | None): Path to the target file. Defaults to None.
            overwrite_modified_references (bool): See ``SolidWorksAdapter.save_file``.
            list_documents (bool): See ``SolidWorksAdapter.save_file``; passed
                on only when set.

        Returns:
            AdapterResult[Any]: The result produced by the operation.
        """
        extras = {"list_documents": True} if list_documents else {}
        return await self._execute_with_pool(
            "save_file",
            lambda adapter: adapter.save_file(
                file_path, overwrite_modified_references, **extras
            ),
        )

    async def create_part(
        self,
        name: str | None = None,
        units: str | None = None,
        template: str | None = None,
        *,
        list_documents: bool = False,
    ) -> AdapterResult[SolidWorksModel]:
        """Create part using pool.

        Args:
            name (str | None): The name value. Defaults to None.
            units (str | None): The units value. Defaults to None.
            template (str | None): Template file path. Defaults to None.
            list_documents (bool): See ``SolidWorksAdapter.create_part``;
                passed on only when set.

        Returns:
            AdapterResult[SolidWorksModel]: The result produced by the operation.
        """

        async def _op(adapter: SolidWorksAdapter) -> AdapterResult[SolidWorksModel]:
            """Build internal op.

            Args:
                adapter (SolidWorksAdapter): Adapter instance used for the operation.

            Returns:
                AdapterResult[SolidWorksModel]: The result produced by the operation.
            """
            if list_documents:
                # An adapter that lists documents takes every argument.
                return await adapter.create_part(
                    name, units, template, list_documents=True
                )
            if template is not None:
                # No zero-arg retry: dropping the template would silently
                # build the document from a different one.
                return await adapter.create_part(name, units, template)
            if name is None and units is None:
                return await adapter.create_part()
            result = await self._invoke_with_optional_args(
                adapter, "create_part", name, units
            )
            return cast(AdapterResult[SolidWorksModel], result)

        return await self._execute_with_pool("create_part", _op)

    async def create_assembly(
        self,
        name: str | None = None,
        template: str | None = None,
        *,
        list_documents: bool = False,
    ) -> AdapterResult[SolidWorksModel]:
        """Create assembly using pool.

        Args:
            name (str | None): The name value. Defaults to None.
            template (str | None): Template file path. Defaults to None.
            list_documents (bool): See ``SolidWorksAdapter.create_assembly``;
                passed on only when set.

        Returns:
            AdapterResult[SolidWorksModel]: The result produced by the operation.
        """

        async def _op(adapter: SolidWorksAdapter) -> AdapterResult[SolidWorksModel]:
            """Build internal op.

            Args:
                adapter (SolidWorksAdapter): Adapter instance used for the operation.

            Returns:
                AdapterResult[SolidWorksModel]: The result produced by the operation.
            """
            if list_documents:
                return await adapter.create_assembly(
                    name, template, list_documents=True
                )
            if template is not None:
                return await adapter.create_assembly(name, template)
            if name is None:
                return await adapter.create_assembly()
            result = await self._invoke_with_optional_args(
                adapter, "create_assembly", name
            )
            return cast(AdapterResult[SolidWorksModel], result)

        return await self._execute_with_pool("create_assembly", _op)

    async def create_drawing(
        self, name: str | None = None, template: str | None = None
    ) -> AdapterResult[SolidWorksModel]:
        """Create drawing using pool.

        Args:
            name (str | None): The name value. Defaults to None.
            template (str | None): Template file path. Defaults to None.

        Returns:
            AdapterResult[SolidWorksModel]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "create_drawing", lambda adapter: adapter.create_drawing(name, template)
        )

    # Feature operations

    async def create_extrusion(
        self, params: ExtrusionParameters
    ) -> AdapterResult[SolidWorksFeature]:
        """Create extrusion using pool.

        Args:
            params (ExtrusionParameters): The params value.

        Returns:
            AdapterResult[SolidWorksFeature]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "create_extrusion", lambda adapter: adapter.create_extrusion(params)
        )

    async def create_cut_extrude(
        self, params: ExtrusionParameters
    ) -> AdapterResult[SolidWorksFeature]:
        """Create cut-extrude using pool."""
        return await self._execute_with_pool(
            "create_cut_extrude", lambda adapter: adapter.create_cut_extrude(params)
        )

    async def add_fillet(
        self, radius: float, edge_names: list[str]
    ) -> AdapterResult[SolidWorksFeature]:
        """Add fillet using pool."""
        return await self._execute_with_pool(
            "add_fillet", lambda adapter: adapter.add_fillet(radius, edge_names)
        )

    async def add_chamfer(
        self,
        distance: float,
        edge_names: list[str],
        angle: float = 45.0,
        flip: bool = False,
    ) -> AdapterResult[SolidWorksFeature]:
        """Add chamfer using pool."""
        return await self._execute_with_pool(
            "add_chamfer",
            lambda adapter: adapter.add_chamfer(distance, edge_names, angle, flip),
        )

    async def get_selected_entities(self) -> AdapterResult[list[dict[str, Any]]]:
        """Report the current UI selection using pool."""
        return await self._execute_with_pool(
            "get_selected_entities", lambda adapter: adapter.get_selected_entities()
        )

    async def select_feature(
        self, feature_name: str, append: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Select a named feature using pool."""
        return await self._execute_with_pool(
            "select_feature",
            lambda adapter: adapter.select_feature(feature_name, append),
        )

    async def select_face_edges(
        self,
        point: list[float] | None = None,
        side: str | None = None,
        plane: str | None = None,
        edge_type: str = "all",
        append: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Multi-select a face's edges using pool."""
        return await self._execute_with_pool(
            "select_face_edges",
            lambda adapter: adapter.select_face_edges(
                point, side, plane, edge_type, append
            ),
        )

    async def select_edges(
        self, query: dict[str, Any], append: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Multi-select edges by rule using pool."""
        return await self._execute_with_pool(
            "select_edges", lambda adapter: adapter.select_edges(query, append)
        )

    async def query_geometry(
        self,
        point_mm: list[float],
        radius_mm: float = 2.0,
        kinds: str = "both",
        limit: int = 10,
        read_all: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """List the faces and edges near a point using pool."""
        return await self._execute_with_pool(
            "query_geometry",
            lambda adapter: adapter.query_geometry(
                point_mm, radius_mm, kinds, limit, read_all
            ),
        )

    async def set_visibility(
        self,
        names: list[str] | None = None,
        types: list[str] | None = None,
        visible: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Show or hide reference geometry and sketches using pool."""
        return await self._execute_with_pool(
            "set_visibility",
            lambda adapter: adapter.set_visibility(names, types, visible),
        )

    async def check_wall_thickness(
        self,
        min_wall_mm: float = 0.8,
        max_rays: int = 5000,
        exclude_boxes_mm: list[list[float]] | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Measure wall thickness using pool."""
        return await self._execute_with_pool(
            "check_wall_thickness",
            lambda adapter: adapter.check_wall_thickness(
                min_wall_mm, max_rays, exclude_boxes_mm
            ),
        )

    async def check_printability(
        self,
        build_direction: str | list[float] | None,
        support_angle_deg: float = 45.0,
        min_bridge_mm: float = 5.0,
        orientations: int = 0,
        min_feature_mm: float | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Check printability using pool."""
        return await self._execute_with_pool(
            "check_printability",
            lambda adapter: adapter.check_printability(
                build_direction,
                support_angle_deg,
                min_bridge_mm,
                orientations,
                min_feature_mm,
            ),
        )

    async def run_api_snippet(
        self, code: str, timeout_s: float = 60.0, compile_only: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Run an API snippet using pool."""
        return await self._execute_with_pool(
            "run_api_snippet",
            lambda adapter: adapter.run_api_snippet(code, timeout_s, compile_only),
        )

    async def edit_feature(
        self, name: str, changes: dict[str, Any]
    ) -> AdapterResult[dict[str, Any]]:
        """Edit a feature's parameters using pool."""
        return await self._execute_with_pool(
            "edit_feature", lambda adapter: adapter.edit_feature(name, changes)
        )

    async def set_rollback(
        self, before: str | None = None, after: str | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Move the rollback bar using pool."""
        return await self._execute_with_pool(
            "set_rollback", lambda adapter: adapter.set_rollback(before, after)
        )

    async def edit_sketch(self, name: str) -> AdapterResult[dict[str, Any]]:
        """Open an existing sketch using pool."""
        return await self._execute_with_pool(
            "edit_sketch", lambda adapter: adapter.edit_sketch(name)
        )

    async def delete_sketch_entities(
        self, entity_ids: list[str]
    ) -> AdapterResult[dict[str, Any]]:
        """Delete sketch entities using pool."""
        return await self._execute_with_pool(
            "delete_sketch_entities",
            lambda adapter: adapter.delete_sketch_entities(entity_ids),
        )

    async def delete_all_sketch_entities(self) -> AdapterResult[dict[str, Any]]:
        """Delete every entity of the open sketch using pool."""
        return await self._execute_with_pool(
            "delete_all_sketch_entities",
            lambda adapter: adapter.delete_all_sketch_entities(),
        )

    async def rebuild_model(
        self, top_level_only: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Force a rebuild using pool."""
        return await self._execute_with_pool(
            "rebuild_model", lambda adapter: adapter.rebuild_model(top_level_only)
        )

    async def create_reference_plane(
        self,
        reference: str,
        offset: float = 0.0,
        angle: float = 0.0,
        flip: bool = False,
        axis: str | None = None,
        face_point: list[float] | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Create reference plane using pool."""
        return await self._execute_with_pool(
            "create_reference_plane",
            lambda adapter: adapter.create_reference_plane(
                reference, offset, angle, flip, axis, face_point
            ),
        )

    async def create_axis(self, reference: str) -> AdapterResult[dict[str, Any]]:
        """Create reference axis using pool."""
        return await self._execute_with_pool(
            "create_axis", lambda adapter: adapter.create_axis(reference)
        )

    async def create_axis_through(
        self, point_mm: list[float], second_point_mm: list[float]
    ) -> AdapterResult[dict[str, Any]]:
        """Create a reference axis through two points using pool."""
        return await self._execute_with_pool(
            "create_axis_through",
            lambda adapter: adapter.create_axis_through(point_mm, second_point_mm),
        )

    async def create_plane_through(
        self, point_mm: list[float], normal: list[float]
    ) -> AdapterResult[dict[str, Any]]:
        """Create a plane through a point, square to a normal, using pool."""
        return await self._execute_with_pool(
            "create_plane_through",
            lambda adapter: adapter.create_plane_through(point_mm, normal),
        )

    async def plane_axes(self, plane: str) -> AdapterResult[dict[str, Any]]:
        """Read a plane's sketch axes using pool."""
        return await self._execute_with_pool(
            "plane_axes", lambda adapter: adapter.plane_axes(plane)
        )

    async def get_open_sketch_axes(self) -> AdapterResult[dict[str, Any]]:
        """Read the open sketch's axes using pool."""
        return await self._execute_with_pool(
            "get_open_sketch_axes", lambda adapter: adapter.get_open_sketch_axes()
        )

    async def create_reference_point(
        self,
        mode: str,
        x: float,
        y: float,
        z: float,
        distance: float | None = None,
        percent: float | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Create a reference point using pool."""
        return await self._execute_with_pool(
            "create_reference_point",
            lambda adapter: adapter.create_reference_point(
                mode, x, y, z, distance, percent
            ),
        )

    async def mirror_feature(
        self,
        features: list[str],
        mirror_plane: str,
        merge: bool = True,
        mirror_bodies: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Mirror solid bodies or features using pool."""
        return await self._execute_with_pool(
            "mirror_feature",
            lambda adapter: adapter.mirror_feature(
                features, mirror_plane, merge, mirror_bodies
            ),
        )

    async def pattern_circular(
        self,
        features: list[str],
        axis: str,
        count: int,
        angle: float = 360.0,
        equal_spacing: bool = True,
        reverse_direction: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Pattern features around an axis using pool."""
        return await self._execute_with_pool(
            "pattern_circular",
            lambda adapter: adapter.pattern_circular(
                features, axis, count, angle, equal_spacing, reverse_direction
            ),
        )

    async def pattern_linear(
        self,
        features: list[str],
        direction: str,
        count: int,
        spacing: float,
        direction2: str | None = None,
        count2: int = 1,
        spacing2: float = 0.0,
        reverse_direction: bool = False,
        reverse_direction2: bool = False,
        bodies: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Pattern features or bodies along directions using pool."""
        return await self._execute_with_pool(
            "pattern_linear",
            lambda adapter: adapter.pattern_linear(
                features,
                direction,
                count,
                spacing,
                direction2,
                count2,
                spacing2,
                reverse_direction,
                reverse_direction2,
                bodies,
            ),
        )

    async def create_revolve(
        self, params: RevolveParameters
    ) -> AdapterResult[SolidWorksFeature]:
        """Create revolve using pool.

        Args:
            params (RevolveParameters): The params value.

        Returns:
            AdapterResult[SolidWorksFeature]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "create_revolve", lambda adapter: adapter.create_revolve(params)
        )

    async def create_sweep(
        self, params: SweepParameters
    ) -> AdapterResult[SolidWorksFeature]:
        """Create sweep using pool.

        Args:
            params (SweepParameters): The params value.

        Returns:
            AdapterResult[SolidWorksFeature]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "create_sweep", lambda adapter: adapter.create_sweep(params)
        )

    async def create_loft(
        self, params: LoftParameters
    ) -> AdapterResult[SolidWorksFeature]:
        """Create loft using pool.

        Args:
            params (LoftParameters): The params value.

        Returns:
            AdapterResult[SolidWorksFeature]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "create_loft", lambda adapter: adapter.create_loft(params)
        )

    # Sketch operations

    async def create_sketch(self, plane: str) -> AdapterResult[str]:
        """Create sketch using pool.

        Args:
            plane (str): The plane value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "create_sketch", lambda adapter: adapter.create_sketch(plane)
        )

    async def add_line(
        self, x1: float, y1: float, x2: float, y2: float
    ) -> AdapterResult[str]:
        """Add line using pool.

        Args:
            x1 (float): The x1 value.
            y1 (float): The y1 value.
            x2 (float): The x2 value.
            y2 (float): The y2 value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "add_line", lambda adapter: adapter.add_line(x1, y1, x2, y2)
        )

    async def add_centerline(
        self, x1: float, y1: float, x2: float, y2: float
    ) -> AdapterResult[str]:
        """Add centerline using pool.

        Args:
            x1 (float): The x1 value.
            y1 (float): The y1 value.
            x2 (float): The x2 value.
            y2 (float): The y2 value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "add_centerline",
            lambda adapter: adapter.add_centerline(x1, y1, x2, y2),
        )

    async def add_circle(
        self, center_x: float, center_y: float, radius: float
    ) -> AdapterResult[str]:
        """Add circle using pool.

        Args:
            center_x (float): The center x value.
            center_y (float): The center y value.
            radius (float): The radius value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "add_circle", lambda adapter: adapter.add_circle(center_x, center_y, radius)
        )

    async def add_rectangle(
        self, x1: float, y1: float, x2: float, y2: float
    ) -> AdapterResult[str]:
        """Add rectangle using pool.

        Args:
            x1 (float): The x1 value.
            y1 (float): The y1 value.
            x2 (float): The x2 value.
            y2 (float): The y2 value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "add_rectangle", lambda adapter: adapter.add_rectangle(x1, y1, x2, y2)
        )

    async def add_arc(
        self,
        center_x: float,
        center_y: float,
        start_x: float,
        start_y: float,
        end_x: float,
        end_y: float,
        direction: str = "ccw",
    ) -> AdapterResult[str]:
        """Add arc using pool.

        Args:
            center_x (float): Arc center X coordinate.
            center_y (float): Arc center Y coordinate.
            start_x (float): Arc start X coordinate.
            start_y (float): Arc start Y coordinate.
            end_x (float): Arc end X coordinate.
            end_y (float): Arc end Y coordinate.
            direction (str): ``"ccw"`` (default) or ``"cw"``.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "add_arc",
            lambda adapter: adapter.add_arc(
                center_x,
                center_y,
                start_x,
                start_y,
                end_x,
                end_y,
                direction,
            ),
        )

    async def add_sketch_outlines(
        self, outlines: list[dict[str, Any]]
    ) -> AdapterResult[dict[str, Any]]:
        """Draw outlines in the open sketch using pool.

        Args:
            outlines (list[dict[str, Any]]): The resolved outlines.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "add_sketch_outlines",
            lambda adapter: adapter.add_sketch_outlines(outlines),
        )

    async def add_sketch_entities(
        self, items: list[dict[str, Any]], rollback_on_error: bool = True
    ) -> AdapterResult[dict[str, Any]]:
        """Draw sketch entities in one operation using pool.

        Args:
            items (list[dict[str, Any]]): The entities, in order.
            rollback_on_error (bool): Delete what the call drew when one fails.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "add_sketch_entities",
            lambda adapter: adapter.add_sketch_entities(items, rollback_on_error),
        )

    async def add_sketch_text(
        self,
        text: str,
        x: float = 0.0,
        y: float = 0.0,
        height: float | None = None,
        font: str | None = None,
        angle: float = 0.0,
        bold: bool = False,
        italic: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Write text in the open sketch using pool."""
        return await self._execute_with_pool(
            "add_sketch_text",
            lambda adapter: adapter.add_sketch_text(
                text, x, y, height, font, angle, bold, italic
            ),
        )

    async def set_sketch_construction(
        self, entity_ids: list[str], construction: bool = True
    ) -> AdapterResult[dict[str, Any]]:
        """Set sketch entities' construction state using pool.

        Args:
            entity_ids (list[str]): The sketch entity ids.
            construction (bool): True for construction geometry.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "set_sketch_construction",
            lambda adapter: adapter.set_sketch_construction(entity_ids, construction),
        )

    async def add_spline(self, points: list[dict[str, float]]) -> AdapterResult[str]:
        """Add spline using pool.

        Args:
            points (list[dict[str, float]]): The points value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "add_spline", lambda adapter: adapter.add_spline(points)
        )

    async def add_polygon(
        self, center_x: float, center_y: float, radius: float, sides: int
    ) -> AdapterResult[str]:
        """Add polygon using pool.

        Args:
            center_x (float): The center x value.
            center_y (float): The center y value.
            radius (float): The radius value.
            sides (int): The sides value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "add_polygon",
            lambda adapter: adapter.add_polygon(center_x, center_y, radius, sides),
        )

    async def add_ellipse(
        self,
        center_x: float,
        center_y: float,
        major_axis: float,
        minor_axis: float,
    ) -> AdapterResult[str]:
        """Add ellipse using pool.

        Args:
            center_x (float): The center x value.
            center_y (float): The center y value.
            major_axis (float): The major axis value.
            minor_axis (float): The minor axis value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "add_ellipse",
            lambda adapter: adapter.add_ellipse(
                center_x, center_y, major_axis, minor_axis
            ),
        )

    async def sketch_linear_pattern(
        self,
        entities: list[str],
        direction_x: float,
        direction_y: float,
        spacing: float,
        count: int,
        add_dimensions: bool = True,
    ) -> AdapterResult[str]:
        """Sketch linear pattern using pool.

        Args:
            entities (list[str]): The entities value.
            direction_x (float): The direction x value.
            direction_y (float): The direction y value.
            spacing (float): The spacing value.
            count (int): The count value.
            add_dimensions (bool): Add the spacing and count dimensions.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "sketch_linear_pattern",
            lambda adapter: adapter.sketch_linear_pattern(
                entities, direction_x, direction_y, spacing, count, add_dimensions
            ),
        )

    async def sketch_circular_pattern(
        self,
        entities: list[str],
        angle: float,
        count: int,
        center_x: float = 0.0,
        center_y: float = 0.0,
        add_dimensions: bool = True,
    ) -> AdapterResult[str]:
        """Sketch circular pattern using pool.

        Args:
            entities (list[str]): The entities value.
            angle (float): The angle value.
            count (int): The count value.
            center_x (float): The centre's x, sketch mm.
            center_y (float): The centre's y, sketch mm.
            add_dimensions (bool): Add the radius, angle and count dimensions.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "sketch_circular_pattern",
            lambda adapter: adapter.sketch_circular_pattern(
                entities, angle, count, center_x, center_y, add_dimensions
            ),
        )

    async def sketch_mirror(
        self, entities: list[str], mirror_line: str
    ) -> AdapterResult[str]:
        """Sketch mirror using pool.

        Args:
            entities (list[str]): The entities value.
            mirror_line (str): The mirror line value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "sketch_mirror",
            lambda adapter: adapter.sketch_mirror(entities, mirror_line),
        )

    async def sketch_offset(
        self,
        entities: list[str],
        offset_distance: float,
        reverse_direction: bool,
    ) -> AdapterResult[str]:
        """Sketch offset using pool.

        Args:
            entities (list[str]): The entities value.
            offset_distance (float): The offset distance value.
            reverse_direction (bool): The reverse direction value.

        Returns:
            AdapterResult[str]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "sketch_offset",
            lambda adapter: adapter.sketch_offset(
                entities, offset_distance, reverse_direction
            ),
        )

    async def add_sketch_constraint(
        self,
        entity1: str,
        entity2: str | None,
        relation_type: str,
        entity3: str | None = None,
    ) -> AdapterResult[str]:
        """Add sketch constraint using pool."""
        return await self._execute_with_pool(
            "add_sketch_constraint",
            lambda adapter: adapter.add_sketch_constraint(
                entity1,
                entity2,
                relation_type,
                entity3,
            ),
        )

    async def add_sketch_dimension(
        self,
        entity1: str,
        entity2: str | None,
        dimension_type: str,
        value: float,
    ) -> AdapterResult[str]:
        """Add sketch dimension using pool."""
        return await self._execute_with_pool(
            "add_sketch_dimension",
            lambda adapter: adapter.add_sketch_dimension(
                entity1,
                entity2,
                dimension_type,
                value,
            ),
        )

    async def check_sketch_fully_defined(
        self, sketch_name: str | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Check sketch definition status using pool."""
        return await self._execute_with_pool(
            "check_sketch_fully_defined",
            lambda adapter: adapter.check_sketch_fully_defined(sketch_name),
        )

    async def exit_sketch(self) -> AdapterResult[None]:
        """Exit sketch using pool.

        Returns:
            AdapterResult[None]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "exit_sketch", lambda adapter: adapter.exit_sketch()
        )

    # Analysis operations

    async def get_mass_properties(self) -> AdapterResult[MassProperties]:
        """Get mass properties using pool.

        Returns:
            AdapterResult[MassProperties]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "get_mass_properties", lambda adapter: adapter.get_mass_properties()
        )

    async def get_model_info(self) -> AdapterResult[dict[str, object]]:
        """Get active model metadata using pool.

        Returns:
            AdapterResult[dict[str, object]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "get_model_info", lambda adapter: adapter.get_model_info()
        )

    async def list_features(
        self, include_suppressed: bool = False, max_assembly_depth: int = 2
    ) -> AdapterResult[list[dict[str, object]]]:
        """List model features using pool.

        Args:
            include_suppressed (bool): The include suppressed value. Defaults to False.
            max_assembly_depth (int): Sub-assembly recursion depth. Defaults to 2.

        Returns:
            AdapterResult[list[dict[str, object]]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "list_features",
            lambda adapter: adapter.list_features(
                include_suppressed, max_assembly_depth
            ),
        )

    async def list_configurations(self) -> AdapterResult[list[str]]:
        """List model configurations using pool.

        Returns:
            AdapterResult[list[str]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "list_configurations", lambda adapter: adapter.list_configurations()
        )

    async def manage_configurations(
        self, action: str, name: str, new_name: str | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Add, activate, rename or delete a configuration using pool."""
        return await self._execute_with_pool(
            "manage_configurations",
            lambda adapter: adapter.manage_configurations(action, name, new_name),
        )

    async def execute_macro(
        self, params: dict[str, Any]
    ) -> AdapterResult[dict[str, Any]]:
        """Provide execute macro support for the connection pool adapter.

        Args:
            params (dict[str, Any]): The params value.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "execute_macro",
            lambda adapter: adapter.execute_macro(params),  # type: ignore[attr-defined]
        )

    # Export operations

    async def export_image(self, payload: dict) -> AdapterResult[dict]:
        """Export viewport image using pool.

        Args:
            payload (dict): The payload value.

        Returns:
            AdapterResult[dict]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "export_image", lambda adapter: adapter.export_image(payload)
        )

    async def export_file(
        self, file_path: str, format_type: str
    ) -> AdapterResult[None]:
        """Export file using pool.

        Args:
            file_path (str): Path to the target file.
            format_type (str): The format type value.

        Returns:
            AdapterResult[None]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "export_file", lambda adapter: adapter.export_file(file_path, format_type)
        )

    async def export_stl_with_settings(
        self, file_path: str, settings: dict[str, Any]
    ) -> AdapterResult[dict[str, Any]]:
        """Export STL with mesh settings using pool.

        Args:
            file_path (str): Path to the ``.stl`` file.
            settings (dict[str, Any]): The mesh settings.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "export_stl_with_settings",
            lambda adapter: adapter.export_stl_with_settings(file_path, settings),
        )

    # Dimension operations

    async def get_dimension(
        self, name: str, configurations: str | list[str] | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Get dimension using pool.

        Args:
            name (str): The name value.
            configurations (str | list[str] | None): Also read it there.

        Returns:
            AdapterResult[dict[str, Any]]: ``value``, ``units`` and ``kind``.
        """
        given = configurations_kwargs(configurations)
        return await self._execute_with_pool(
            "get_dimension", lambda adapter: adapter.get_dimension(name, **given)
        )

    async def set_dimension(
        self, name: str, value: float, configurations: str | list[str] | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Set dimension using pool.

        Args:
            name (str): The name value.
            value (float): The value value.
            configurations (str | list[str] | None): Set it only there.

        Returns:
            AdapterResult[dict[str, Any]]: ``old_value``, ``new_value``, ``units``
            and ``kind``.
        """
        given = configurations_kwargs(configurations)
        return await self._execute_with_pool(
            "set_dimension",
            lambda adapter: adapter.set_dimension(name, value, **given),
        )

    async def set_units(self, unit_system: str) -> AdapterResult[dict[str, Any]]:
        """Set document units using pool.

        Args:
            unit_system (str): One of ``mm``, ``cm``, ``m``, ``in``, ``ft``.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "set_units", lambda adapter: adapter.set_units(unit_system)
        )

    async def list_open_documents(self) -> AdapterResult[list[dict[str, Any]]]:
        """List open documents using pool.

        Returns:
            AdapterResult[list[dict[str, Any]]]: The result produced by the
            operation.
        """
        return await self._execute_with_pool(
            "list_open_documents", lambda adapter: adapter.list_open_documents()
        )

    async def activate_document(
        self, title_or_path: str, *, list_documents: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Activate an open document using pool.

        Args:
            title_or_path (str): Title, full path, or file name of an open
                document.
            list_documents (bool): See ``SolidWorksAdapter.activate_document``;
                passed on only when set.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        extras = {"list_documents": True} if list_documents else {}
        return await self._execute_with_pool(
            "activate_document",
            lambda adapter: adapter.activate_document(title_or_path, **extras),
        )

    async def use_document(self, title_or_path: str) -> AdapterResult[dict[str, Any]]:
        """Use an open document through the pool.

        Args:
            title_or_path (str): Title, full path, or file name of an open
                document.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "use_document", lambda adapter: adapter.use_document(title_or_path)
        )

    def take_document_notice(self) -> str | None:
        """The first pooled adapter's shared-document warning, if any.

        Returns:
            str | None: The warning, or None.
        """
        notices = [adapter.take_document_notice() for adapter in self.pool]
        return next((notice for notice in notices if notice), None)

    def connection_problem(self) -> str | None:
        """The first pooled adapter's reason for not being connected, if any.

        Returns:
            str | None: The reason, or None.
        """
        problems = (adapter.connection_problem() for adapter in self.pool)
        return next((problem for problem in problems if problem), None)

    # Assembly operations

    async def insert_component(
        self,
        file_path: str,
        x: float = 0.0,
        y: float = 0.0,
        z: float = 0.0,
        fixed: bool | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Insert component using pool.

        Args:
            file_path (str): Path to the target file.
            x (float): X position in millimetres. Defaults to 0.0.
            y (float): Y position in millimetres. Defaults to 0.0.
            z (float): Z position in millimetres. Defaults to 0.0.
            fixed (bool | None): Fix (True) or float (False) it; None leaves
                SolidWorks' choice (the first component is fixed).

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "insert_component",
            lambda adapter: adapter.insert_component(file_path, x, y, z, fixed),
        )

    async def set_component_transform(
        self,
        component: str,
        origin_mm: list[float] | None = None,
        rotation_rows: list[list[float]] | None = None,
        fixed: bool | None = None,
        turn_axis: list[float] | None = None,
        turn_pivot_mm: list[float] | None = None,
        turn_deg: float = 0.0,
    ) -> AdapterResult[dict[str, Any]]:
        """Place a component using pool."""
        return await self._execute_with_pool(
            "set_component_transform",
            lambda adapter: adapter.set_component_transform(
                component,
                origin_mm,
                rotation_rows,
                fixed,
                turn_axis,
                turn_pivot_mm,
                turn_deg,
            ),
        )

    async def list_components(self) -> AdapterResult[list[str]]:
        """List components using pool.

        Returns:
            AdapterResult[list[str]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "list_components", lambda adapter: adapter.list_components()
        )

    async def get_model_geometry_summary(self) -> AdapterResult[dict[str, Any]]:
        """Summarise the active document using pool.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "get_model_geometry_summary",
            lambda adapter: adapter.get_model_geometry_summary(),
        )

    async def get_application_info(self) -> AdapterResult[dict[str, Any]]:
        """Describe the connected SolidWorks using pool.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "get_application_info",
            lambda adapter: adapter.get_application_info(),
        )

    async def create_drawing_view(
        self, payload: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Create a drawing view using pool.

        Args:
            payload (Any): Tool payload for the drawing view.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "create_drawing_view", lambda adapter: adapter.create_drawing_view(payload)
        )

    async def add_drawing_view(
        self, payload: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Add a drawing view using pool.

        Args:
            payload (Any): Tool payload for the drawing view.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "add_drawing_view", lambda adapter: adapter.add_drawing_view(payload)
        )

    async def create_technical_drawing(
        self, payload: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Create standard views using pool.

        Args:
            payload (Any): Tool payload for the technical drawing.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "create_technical_drawing",
            lambda adapter: adapter.create_technical_drawing(payload),
        )

    async def add_note(self, payload: Any = None) -> AdapterResult[dict[str, Any]]:
        """Add a drawing note using pool.

        Args:
            payload (Any): Tool payload for the note.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "add_note", lambda adapter: adapter.add_note(payload)
        )

    async def list_drawing_views(self) -> AdapterResult[list[str]]:
        """List drawing views using pool.

        Returns:
            AdapterResult[list[str]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "list_drawing_views", lambda adapter: adapter.list_drawing_views()
        )

    async def auto_center_marks(
        self,
        view_name: str,
        mark_holes: bool = True,
        mark_fillets: bool = False,
        mark_slots: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Auto-insert drawing centre marks using pool."""
        return await self._execute_with_pool(
            "auto_center_marks",
            lambda adapter: adapter.auto_center_marks(
                view_name, mark_holes, mark_fillets, mark_slots
            ),
        )

    async def save_body_as_part(
        self,
        body_name: str,
        file_path: str,
        assembly_path: str | None = None,
        *,
        list_documents: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Save a body to a new part using pool."""
        extras = {"list_documents": True} if list_documents else {}
        return await self._execute_with_pool(
            "save_body_as_part",
            lambda adapter: adapter.save_body_as_part(
                body_name, file_path, assembly_path, **extras
            ),
        )

    async def import_model(
        self,
        file_path: str,
        save_path: str | None = None,
        *,
        into: str | None = None,
        overwrite: bool = False,
        stl_units: str = "mm",
        stl_kind: str = "solid",
        max_triangles: int = 200_000,
    ) -> AdapterResult[dict[str, Any]]:
        """Import a STEP, IGES, Parasolid or STL file using pool."""
        return await self._execute_with_pool(
            "import_model",
            lambda adapter: adapter.import_model(
                file_path,
                save_path,
                into=into,
                overwrite=overwrite,
                stl_units=stl_units,
                stl_kind=stl_kind,
                max_triangles=max_triangles,
            ),
        )

    async def get_save_bodies(
        self, feature_name: str | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Read Save Bodies features using pool."""
        return await self._execute_with_pool(
            "get_save_bodies", lambda adapter: adapter.get_save_bodies(feature_name)
        )

    async def edit_save_bodies(
        self, feature_name: str, changes: dict[str, Any]
    ) -> AdapterResult[dict[str, Any]]:
        """Change a Save Bodies feature using pool."""
        return await self._execute_with_pool(
            "edit_save_bodies",
            lambda adapter: adapter.edit_save_bodies(feature_name, changes),
        )

    async def resplit_bodies(
        self, feature_name: str | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Update the Save Bodies files using pool."""
        return await self._execute_with_pool(
            "resplit_bodies", lambda adapter: adapter.resplit_bodies(feature_name)
        )

    async def list_loaded_documents(self) -> AdapterResult[dict[str, Any]]:
        """List loaded documents using pool."""
        return await self._execute_with_pool(
            "list_loaded_documents", lambda adapter: adapter.list_loaded_documents()
        )

    async def close_leftover_documents(
        self, released: list[str] | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Close leftover documents using pool.

        Args:
            released: See ``SolidWorksAdapter.close_leftover_documents``;
                passed on only when given.
        """
        extras = {"released": released} if released else {}
        return await self._execute_with_pool(
            "close_leftover_documents",
            lambda adapter: adapter.close_leftover_documents(**extras),
        )

    async def list_assembly_parts(self) -> AdapterResult[dict[str, Any]]:
        """List an assembly's parts using pool."""
        return await self._execute_with_pool(
            "list_assembly_parts", lambda adapter: adapter.list_assembly_parts()
        )

    async def list_bodies(
        self, visible_only: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """List the active part's solid bodies using pool."""
        return await self._execute_with_pool(
            "list_bodies",
            lambda adapter: adapter.list_bodies(visible_only),
        )

    async def insert_part(
        self,
        file_path: str,
        configuration: str | None = None,
        translate_mm: list[float] | None = None,
        rotate_deg: float = 0.0,
        axis: str = "z",
        rotate_about_mm: list[float] | None = None,
        break_link: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Insert a part's bodies into the active part using pool."""
        return await self._execute_with_pool(
            "insert_part",
            lambda adapter: adapter.insert_part(
                file_path,
                configuration,
                translate_mm,
                rotate_deg,
                axis,
                rotate_about_mm,
                break_link,
            ),
        )

    async def combine_bodies(
        self, operation: str, main: str, tools: list[str]
    ) -> AdapterResult[dict[str, Any]]:
        """Combine bodies of the active part using pool."""
        return await self._execute_with_pool(
            "combine_bodies",
            lambda adapter: adapter.combine_bodies(operation, main, tools),
        )

    async def move_copy_body(
        self,
        bodies: list[str],
        translate_mm: list[float] | None = None,
        rotate_deg: float = 0.0,
        axis: str = "z",
        rotate_about_mm: list[float] | None = None,
        copy: bool = False,
        copies: int = 1,
    ) -> AdapterResult[dict[str, Any]]:
        """Move or copy bodies of the active part using pool."""
        return await self._execute_with_pool(
            "move_copy_body",
            lambda adapter: adapter.move_copy_body(
                bodies, translate_mm, rotate_deg, axis, rotate_about_mm, copy, copies
            ),
        )

    async def delete_keep_body(
        self, bodies: list[str], keep: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Delete bodies, or keep only them, using pool."""
        return await self._execute_with_pool(
            "delete_keep_body",
            lambda adapter: adapter.delete_keep_body(bodies, keep),
        )

    async def split_body(
        self,
        plane: str | None = None,
        sketch: str | None = None,
        body: str | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Split bodies along a plane or sketch using pool."""
        return await self._execute_with_pool(
            "split_body",
            lambda adapter: adapter.split_body(plane, sketch, body),
        )

    async def body_clearance(
        self, body_a: str, body_b: str
    ) -> AdapterResult[dict[str, Any]]:
        """Measure the gap between two bodies using pool."""
        return await self._execute_with_pool(
            "body_clearance",
            lambda adapter: adapter.body_clearance(body_a, body_b),
        )

    async def make_mating_negative(
        self,
        target: str,
        tools: list[str],
        clearance_mm: float,
        directions: int = 32,
        axis: str = "y",
        method: str = "auto",
    ) -> AdapterResult[dict[str, Any]]:
        """Cut a mating negative with clearance using pool."""
        return await self._execute_with_pool(
            "make_mating_negative",
            lambda adapter: adapter.make_mating_negative(
                target, tools, clearance_mm, directions, axis, method
            ),
        )

    async def check_interference(
        self, params: Any = None
    ) -> AdapterResult[dict[str, Any]]:
        """Check interference using pool.

        Args:
            params (Any): Optional interference-detection settings.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "check_interference", lambda adapter: adapter.check_interference(params)
        )

    async def measure_clearance(
        self,
        component_a: str,
        component_b: str,
        coarse: bool = False,
        timeout_s: float | None = None,
        faces: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Measure the clearance between two components using pool."""
        return await self._execute_with_pool(
            "measure_clearance",
            lambda adapter: adapter.measure_clearance(
                component_a, component_b, coarse, timeout_s, faces
            ),
        )

    async def rotation_clearance(
        self,
        moving: str,
        other: str,
        axis: list[float],
        pivot_mm: list[float] | None = None,
        range_deg: list[float] | None = None,
        step_deg: float = 5.0,
        tolerance_deg: float = 0.1,
    ) -> AdapterResult[dict[str, Any]]:
        """Sweep a turn for clearance using pool."""
        return await self._execute_with_pool(
            "rotation_clearance",
            lambda adapter: adapter.rotation_clearance(
                moving, other, axis, pivot_mm, range_deg, step_deg, tolerance_deg
            ),
        )

    async def linear_travel(
        self,
        moving: str,
        direction: list[float],
        others: list[str] | None = None,
        axis_frame: str = "assembly",
        range_mm: list[float] | None = None,
        step_mm: float = 1.0,
        tolerance_mm: float = 0.01,
    ) -> AdapterResult[dict[str, Any]]:
        """Slide a part along a line for its contacts using pool."""
        return await self._execute_with_pool(
            "linear_travel",
            lambda adapter: adapter.linear_travel(
                moving, direction, others, axis_frame, range_mm, step_mm, tolerance_mm
            ),
        )

    async def enclosed_volume(
        self,
        components: list[str] | None = None,
        box_mm: list[float] | None = None,
        min_volume_mm3: float = 0.01,
    ) -> AdapterResult[dict[str, Any]]:
        """Measure the cavities components close using pool."""
        return await self._execute_with_pool(
            "enclosed_volume",
            lambda adapter: adapter.enclosed_volume(components, box_mm, min_volume_mm3),
        )

    async def volume_by_plane(
        self,
        plane: str | None = None,
        point_mm: list[float] | None = None,
        normal: list[float] | None = None,
        bodies: list[str] | None = None,
        enclosed: bool = False,
        density_g_cm3: float | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Measure volume on each side of a plane using pool."""
        return await self._execute_with_pool(
            "volume_by_plane",
            lambda adapter: adapter.volume_by_plane(
                plane, point_mm, normal, bodies, enclosed, density_g_cm3
            ),
        )

    async def cross_section(
        self,
        plane: str | None = None,
        point_mm: list[float] | None = None,
        normal: list[float] | None = None,
        axis: list[float] | None = None,
        axis_point_mm: list[float] | None = None,
        include: list[str] | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Measure the section at a plane using pool."""
        return await self._execute_with_pool(
            "cross_section",
            lambda adapter: adapter.cross_section(
                plane, point_mm, normal, axis, axis_point_mm, include
            ),
        )

    async def set_density(
        self, density_g_cm3: float, remove_material: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Set a part's document density using pool."""
        return await self._execute_with_pool(
            "set_density",
            lambda adapter: adapter.set_density(density_g_cm3, remove_material),
        )

    async def delete_feature(
        self, name: str, delete_absorbed: bool = False
    ) -> AdapterResult[dict[str, Any]]:
        """Delete a feature using pool.

        Args:
            name (str): Feature or sketch name.
            delete_absorbed (bool): Delete the feature's own sketch with it.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "delete_feature",
            lambda adapter: adapter.delete_feature(name, delete_absorbed),
        )

    async def suppress_feature(
        self,
        name: str,
        suppress: bool = True,
        configurations: str | list[str] | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Suppress or unsuppress a feature using pool.

        Args:
            name (str): Feature, mate or component name.
            suppress (bool): True to suppress, False to unsuppress.
            configurations (str | list[str] | None): Change it only there.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        given = configurations_kwargs(configurations)
        return await self._execute_with_pool(
            "suppress_feature",
            lambda adapter: adapter.suppress_feature(name, suppress, **given),
        )

    async def rename_feature(
        self, old_name: str, new_name: str
    ) -> AdapterResult[dict[str, Any]]:
        """Rename a feature using pool.

        Args:
            old_name (str): Current feature name.
            new_name (str): New feature name.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "rename_feature",
            lambda adapter: adapter.rename_feature(old_name, new_name),
        )

    async def undo(self, count: int = 1) -> AdapterResult[dict[str, Any]]:
        """Undo using pool.

        Args:
            count (int): Number of steps to undo.

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "undo", lambda adapter: adapter.undo(count)
        )

    async def set_component_state(
        self,
        component: str,
        fixed: bool | None = None,
        flexible: bool | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Set a component's state using pool."""
        return await self._execute_with_pool(
            "set_component_state",
            lambda adapter: adapter.set_component_state(component, fixed, flexible),
        )

    async def set_component_visibility(
        self, components: list[str], visible: bool
    ) -> AdapterResult[dict[str, Any]]:
        """Hide or show components using pool."""
        return await self._execute_with_pool(
            "set_component_visibility",
            lambda adapter: adapter.set_component_visibility(components, visible),
        )

    async def replace_component(
        self,
        component: str,
        file_path: str,
        configuration: str | None = None,
        all_instances: bool = False,
        reattach_mates: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Replace a component using pool."""
        return await self._execute_with_pool(
            "replace_component",
            lambda adapter: adapter.replace_component(
                component, file_path, configuration, all_instances, reattach_mates
            ),
        )

    async def get_appearance(
        self, component: str | None = None, body: str | None = None
    ) -> AdapterResult[dict[str, Any]]:
        """Read an appearance using pool."""
        return await self._execute_with_pool(
            "get_appearance",
            lambda adapter: adapter.get_appearance(component, body),
        )

    async def set_appearance(
        self,
        rgb: list[int] | None = None,
        transparency: float | None = None,
        preset: str | None = None,
        component: str | None = None,
        body: str | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Set an appearance using pool."""
        return await self._execute_with_pool(
            "set_appearance",
            lambda adapter: adapter.set_appearance(
                rgb, transparency, preset, component, body
            ),
        )

    async def add_mate(
        self,
        component_a: str,
        component_b: str,
        entity_a: str = "Front Plane",
        entity_b: str = "Front Plane",
        mate_type: str = "coincident",
        alignment: str = "aligned",
        distance: float = 0.0,
        angle: float = 0.0,
        face_a: list[float] | None = None,
        face_b: list[float] | None = None,
        flip: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Add mate using pool.

        Args:
            component_a (str): First component instance name.
            component_b (str): Second component instance name.
            entity_a (str): Named feature on the first component. Defaults to
                "Front Plane".
            entity_b (str): Named feature on the second component. Defaults to
                "Front Plane".
            mate_type (str): Mate type. Defaults to "coincident".
            alignment (str): Mate alignment. Defaults to "aligned".
            distance (float): Distance in millimetres. Defaults to 0.0.
            angle (float): Angle in degrees. Defaults to 0.0.
            face_a (list[float] | None): A point on a face of the first
                component, in its part coordinates (mm), instead of entity_a.
            face_b (list[float] | None): The same for the second component.
            flip (bool): Put a distance or angle mate's component on the
                other side (the mate's ``FlipDimension``).

        Returns:
            AdapterResult[dict[str, Any]]: The result produced by the operation.
        """
        return await self._execute_with_pool(
            "add_mate",
            lambda adapter: adapter.add_mate(
                component_a,
                component_b,
                entity_a,
                entity_b,
                mate_type,
                alignment,
                distance,
                angle,
                face_a,
                face_b,
                flip,
            ),
        )

    # --- Engineering-data and drawing-documentation methods ---

    async def list_model_dimensions(
        self,
        feature_name: str | None = None,
    ) -> AdapterResult[list[dict[str, Any]]]:
        """List every dimension in the active part or assembly using pool."""
        return await self._execute_with_pool(
            "list_model_dimensions",
            lambda adapter: adapter.list_model_dimensions(feature_name),
        )

    async def list_equations(self) -> AdapterResult[dict[str, Any]]:
        """List the global variables and equations using pool."""
        return await self._execute_with_pool(
            "list_equations", lambda adapter: adapter.list_equations()
        )

    async def set_equations(
        self, equations: list[str]
    ) -> AdapterResult[dict[str, Any]]:
        """Add or replace equations using pool."""
        return await self._execute_with_pool(
            "set_equations", lambda adapter: adapter.set_equations(equations)
        )

    async def delete_equation(
        self, equation: str | int
    ) -> AdapterResult[dict[str, Any]]:
        """Delete an equation using pool."""
        return await self._execute_with_pool(
            "delete_equation",
            lambda adapter: adapter.delete_equation(equation),
        )

    async def create_thread(
        self,
        size: str,
        edge_point: list[float],
        length_mm: float,
        internal: bool = False,
        diameter_offset_mm: float | None = None,
        start_offset_mm: float | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Make a modeled thread using pool."""
        return await self._execute_with_pool(
            "create_thread",
            lambda adapter: adapter.create_thread(
                size,
                edge_point,
                length_mm,
                internal,
                diameter_offset_mm,
                start_offset_mm,
            ),
        )

    async def create_helix(
        self, params: HelixParameters
    ) -> AdapterResult[dict[str, Any]]:
        """Make a helix or spiral using pool."""
        return await self._execute_with_pool(
            "create_helix", lambda adapter: adapter.create_helix(params)
        )

    async def create_hole_wizard_hole(
        self,
        kind: str,
        size: str,
        face_point: list[float],
        side: str | None = None,
        depth_mm: float | None = None,
        fit: str | None = None,
        thread: str = "cosmetic",
    ) -> AdapterResult[dict[str, Any]]:
        """Make a Hole Wizard hole using pool."""
        return await self._execute_with_pool(
            "create_hole_wizard_hole",
            lambda adapter: adapter.create_hole_wizard_hole(
                kind, size, face_point, side, depth_mm, fit, thread
            ),
        )

    async def measure_entities(
        self,
        entities: list[str],
    ) -> AdapterResult[dict[str, Any]]:
        """Measure one or two selected entities using pool."""
        return await self._execute_with_pool(
            "measure_entities",
            lambda adapter: adapter.measure_entities(entities),
        )

    async def get_material(
        self,
        configuration: str | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Read the material assigned to the active part using pool."""
        return await self._execute_with_pool(
            "get_material",
            lambda adapter: adapter.get_material(configuration),
        )

    async def set_material(
        self,
        material_name: str,
        database: str | None = None,
        configuration: str | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Assign a material to the active part using pool."""
        return await self._execute_with_pool(
            "set_material",
            lambda adapter: adapter.set_material(
                material_name, database, configuration
            ),
        )

    async def list_available_materials(
        self,
        search: str | None = None,
    ) -> AdapterResult[list[dict[str, str]]]:
        """List materials from the configured material libraries using pool."""
        return await self._execute_with_pool(
            "list_available_materials",
            lambda adapter: adapter.list_available_materials(search),
        )

    async def get_custom_properties(
        self,
        configuration: str | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Read the custom properties of the active document using pool."""
        return await self._execute_with_pool(
            "get_custom_properties",
            lambda adapter: adapter.get_custom_properties(configuration),
        )

    async def set_custom_property(
        self,
        name: str,
        value: str,
        configuration: str | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Create or overwrite one custom property using pool."""
        return await self._execute_with_pool(
            "set_custom_property",
            lambda adapter: adapter.set_custom_property(name, value, configuration),
        )

    async def export_flat_pattern(
        self,
        file_path: str,
    ) -> AdapterResult[dict[str, Any]]:
        """Export the active sheet-metal part's flat pattern using pool."""
        return await self._execute_with_pool(
            "export_flat_pattern",
            lambda adapter: adapter.export_flat_pattern(file_path),
        )

    async def insert_model_dimensions(
        self,
        view_name: str | None = None,
        include_hole_wizard: bool = True,
    ) -> AdapterResult[dict[str, Any]]:
        """Bring model dimensions into drawing views using pool."""
        return await self._execute_with_pool(
            "insert_model_dimensions",
            lambda adapter: adapter.insert_model_dimensions(
                view_name, include_hole_wizard
            ),
        )

    async def arrange_dimensions(
        self,
        view_name: str | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Move drawing dimensions so none overlaps, then verify using pool."""
        return await self._execute_with_pool(
            "arrange_dimensions",
            lambda adapter: adapter.arrange_dimensions(view_name),
        )

    async def insert_bom_table(
        self,
        view_name: str,
        template_path: str | None = None,
        bom_type: str = "top_level_only",
        x_mm: float | None = None,
        y_mm: float | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Insert a BOM table anchored to an assembly drawing view using pool."""
        return await self._execute_with_pool(
            "insert_bom_table",
            lambda adapter: adapter.insert_bom_table(
                view_name, template_path, bom_type, x_mm, y_mm
            ),
        )

    async def set_sheet_scale(
        self,
        numerator: float,
        denominator: float,
    ) -> AdapterResult[dict[str, Any]]:
        """Set the active drawing sheet's scale using pool."""
        return await self._execute_with_pool(
            "set_sheet_scale",
            lambda adapter: adapter.set_sheet_scale(numerator, denominator),
        )

    async def add_gtol(
        self,
        characteristic: str,
        tolerance: float,
        x_mm: float,
        y_mm: float,
        diameter_zone: bool = False,
        material_condition: str = "none",
        datums: list[str] | None = None,
        attach_at_mm: tuple[float, float] | None = None,
        dimension: tuple[str, str] | None = None,
    ) -> AdapterResult[dict[str, Any]]:
        """Add a GD&T feature control frame using pool."""
        return await self._execute_with_pool(
            "add_gtol",
            lambda adapter: adapter.add_gtol(
                characteristic,
                tolerance,
                x_mm,
                y_mm,
                diameter_zone,
                material_condition,
                datums,
                attach_at_mm,
                dimension,
            ),
        )

    async def add_datum_tag(
        self,
        label: str,
        attach_at_mm: tuple[float, float],
        x_mm: float,
        y_mm: float,
    ) -> AdapterResult[dict[str, Any]]:
        """Add a datum feature symbol using pool."""
        return await self._execute_with_pool(
            "add_datum_tag",
            lambda adapter: adapter.add_datum_tag(label, attach_at_mm, x_mm, y_mm),
        )

    async def create_standard_drawing(
        self,
        model_path: str,
        output_dir: str | None = None,
        title: str | None = None,
        subtitle: str | None = None,
        drawing_number: str | None = None,
        author: str = "",
        revision: str = "A",
        company: str = "",
        drawn_date: str | None = None,
        notes: list[str] | None = None,
        include_isometric: bool = True,
        write_model_properties: bool = True,
        title_block_text_height_mm: float | None = None,
        include_bom: bool = False,
    ) -> AdapterResult[dict[str, Any]]:
        """Create a complete standard A3 drawing using pool."""
        return await self._execute_with_pool(
            "create_standard_drawing",
            lambda adapter: adapter.create_standard_drawing(
                model_path,
                output_dir,
                title,
                subtitle,
                drawing_number,
                author,
                revision,
                company,
                drawn_date,
                notes,
                include_isometric,
                write_model_properties,
                title_block_text_height_mm,
                include_bom,
            ),
        )


class ConnectionPool:
    """Legacy alias class expected by tests.

    Args:
        create_connection (Callable[[], object | Awaitable[object]]): Factory callable used
                                                                      to create a
                                                                      connection.
        max_size (int): Maximum number of items allowed in the pool. Defaults to 3.
        timeout (float): Maximum time to wait in seconds. Defaults to 30.0.

    Attributes:
        _create_connection (Any): The create connection value.
        _max_size (Any): The max size value.
        _timeout (Any): The timeout value.
    """

    def __init__(
        self,
        create_connection: Callable[[], object | Awaitable[object]],
        max_size: int = 3,
        timeout: float = 30.0,
    ) -> None:
        """Initialize the connection pool.

        Args:
            create_connection (Callable[[], object | Awaitable[object]]): Factory callable used
                                                                          to create a
                                                                          connection.
            max_size (int): Maximum number of items allowed in the pool. Defaults to 3.
            timeout (float): Maximum time to wait in seconds. Defaults to 30.0.

        Returns:
            None: None.
        """
        self._create_connection = create_connection
        self._max_size = max_size
        self._timeout = timeout
        self._available: list[object] = []
        self._in_use: set[int] = set()
        self._all_connections: list[object] = []

    @property
    def size(self) -> int:
        """Provide size support for the connection pool.

        Returns:
            int: The computed numeric result.
        """
        return len(self._all_connections)

    @property
    def active_connections(self) -> int:
        """Provide active connections support for the connection pool.

        Returns:
            int: The computed numeric result.
        """
        return len(self._in_use)

    async def _new_connection(self) -> object:
        """Build internal new connection.

        Returns:
            object: The result produced by the operation.
        """
        conn = self._create_connection()
        if asyncio.iscoroutine(conn):
            conn = await conn
        self._all_connections.append(conn)
        return conn

    async def acquire(self) -> object:
        """Provide acquire support for the connection pool.

        Returns:
            object: The result produced by the operation.

        Raises:
            TimeoutError: No connection available within timeout.
        """
        if self._available:
            conn = self._available.pop()
            self._in_use.add(id(conn))
            return conn

        if len(self._all_connections) < self._max_size:
            conn = await self._new_connection()
            self._in_use.add(id(conn))
            return conn

        end_time = time.time() + self._timeout
        while time.time() < end_time:
            if self._available:
                conn = self._available.pop()
                self._in_use.add(id(conn))
                return conn
            await asyncio.sleep(0.01)

        raise TimeoutError("No connection available within timeout")

    async def release(self, conn: object) -> None:
        """Provide release support for the connection pool.

        Args:
            conn (object): The conn value.

        Returns:
            None: None.
        """
        conn_id = id(conn)
        if conn_id in self._in_use:
            self._in_use.remove(conn_id)
            self._available.append(conn)

    async def cleanup(self) -> None:
        """Provide cleanup support for the connection pool.

        Returns:
            None: None.
        """
        for conn in self._all_connections:
            close = getattr(conn, "close", None)
            if close is None:
                continue
            result = close()
            if asyncio.iscoroutine(result):
                await result

        self._available.clear()
        self._in_use.clear()
        self._all_connections.clear()
