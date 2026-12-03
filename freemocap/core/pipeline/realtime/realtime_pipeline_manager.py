"""
RealtimePipelineManager: lifecycle manager for long-lived realtime pipelines.

Each realtime pipeline is bound to a CameraGroup and runs indefinitely,
processing live frames through detection and (optionally) triangulation.

Responsibilities:
  - Creating/finding pipelines by camera ID set
  - Pushing config updates to running pipelines
  - Streaming aggregated frontend payloads
  - Recording orchestration (start/stop across all pipelines)
  - Orderly shutdown
"""
import logging
import multiprocessing
import multiprocessing.synchronize
from dataclasses import dataclass, field

from skellycam.core.camera_group.camera_group import CameraGroup
from skellycam.core.ipc.process_management.worker_registry import WorkerRegistry
from skellycam.core.types.type_overloads import CameraIdString
from skellytracker.core.detectors.keypoint_detectors.charuco import CharucoBoardDefinition

from freemocap.core.pipeline.abcs.pipeline_manager_abc import PipelineManagerABC
from freemocap.core.pipeline.realtime.camera_node_config import CameraNodeConfig
from freemocap.core.pipeline.realtime.realtime_aggregator_node import RealtimePipelineConfig
from freemocap.core.pipeline.realtime.realtime_aggregator_node_config import RealtimeAggregatorNodeConfig
from freemocap.core.pipeline.realtime.realtime_pipeline import RealtimePipeline
from freemocap.core.types.type_overloads import PipelineIdString
from freemocap.core.viz.frontend_payload import FrontendTrackingPacket

logger = logging.getLogger(__name__)


@dataclass
class RealtimePipelineManager(PipelineManagerABC):
    """
    Manages the lifecycle of realtime (camera-bound) pipelines.

    Each pipeline is a singleton per camera ID set — creating a pipeline
    for an already-tracked camera group returns the existing one (with
    an updated config).
    """

    worker_registry: WorkerRegistry
    lock: multiprocessing.synchronize.Lock = field(default_factory=multiprocessing.Lock)
    pipelines: dict[PipelineIdString, RealtimePipeline] = field(default_factory=dict)
    _calibration_preview_ids: set[PipelineIdString] = field(default_factory=set, init=False)

    # ------------------------------------------------------------------
    # Pipeline CRUD
    # ------------------------------------------------------------------

    def create_pipeline(
        self,
        *,
        camera_group: CameraGroup,
        pipeline_config: RealtimePipelineConfig,
        realtime_camera_ids: list[CameraIdString] | None = None,
    ) -> RealtimePipeline:
        # The camera IDs this pipeline will actually drive: the explicit realtime
        # subset if provided, otherwise every camera in the group. Mirrors the
        # selection logic in RealtimePipeline.create (`pipeline_camera_ids`).
        target_camera_ids = (
            set(realtime_camera_ids)
            if realtime_camera_ids is not None
            else set(camera_group.camera_ids)
        )
        with self.lock:
            # Return existing pipeline for this camera set (with updated config)
            for pipeline in self.pipelines.values():
                if set(pipeline.camera_ids) == target_camera_ids:
                    logger.info(
                        f"Found existing RealtimePipeline [{pipeline.id}] "
                        f"for camera group [{pipeline.camera_group_id}]"
                    )
                    pipeline.update_config(new_config=pipeline_config)
                    return pipeline

            pipeline = RealtimePipeline.create(
                pipeline_config=pipeline_config,
                camera_group=camera_group,
                worker_registry=self.worker_registry,
                realtime_camera_ids=realtime_camera_ids,
            )
            pipeline.start()
            self.pipelines[pipeline.id] = pipeline
            logger.info(
                f"Created RealtimePipeline [{pipeline.id}] "
                f"for camera group [{pipeline.camera_group_id}]"
            )
            return pipeline

    def update_pipeline_config(
        self,
        *,
        pipeline_id: PipelineIdString,
        new_config: RealtimePipelineConfig,
    ) -> RealtimePipeline:
        with self.lock:
            pipeline = self.pipelines.get(pipeline_id)
            if pipeline is None:
                raise KeyError(f"No realtime pipeline with ID '{pipeline_id}'")
            pipeline.update_config(new_config=new_config)
            return pipeline

    def get_pipeline_by_camera_ids(
        self,
        camera_ids: list[CameraIdString],
    ) -> RealtimePipeline | None:
        with self.lock:
            for pipeline in self.pipelines.values():
                if set(pipeline.camera_ids) == set(camera_ids):
                    return pipeline
        return None

    def start_calibration_previews(
        self, *, camera_groups: list[CameraGroup], board: CharucoBoardDefinition,
    ) -> set[PipelineIdString]:
        """Provide live board observations for groups that are only streaming video."""
        covered_groups = {p.camera_group_id for p in self.pipelines.values() if p.alive}
        started: set[PipelineIdString] = set()
        for group in camera_groups:
            if group.id in covered_groups:
                continue
            config = RealtimePipelineConfig(
                camera_node_config=CameraNodeConfig(charuco_board=board, skeleton_tracking_enabled=False),
                aggregator_config=RealtimeAggregatorNodeConfig(triangulation_enabled=False),
            )
            try:
                pipeline = self.create_pipeline(camera_group=group, pipeline_config=config)
            except Exception:
                logger.exception("Could not start live calibration preview for camera group %s", group.id)
                continue
            started.add(pipeline.id)
            self._calibration_preview_ids.add(pipeline.id)
        return started

    def stop_calibration_previews(self, pipeline_ids: set[PipelineIdString] | None = None) -> None:
        with self.lock:
            retired = self._calibration_preview_ids.copy() if pipeline_ids is None else self._calibration_preview_ids & pipeline_ids
            self._calibration_preview_ids.difference_update(retired)
            for pipeline_id in retired:
                pipeline = self.pipelines.pop(pipeline_id, None)
                if pipeline is not None:
                    try:
                        pipeline.shutdown()
                    except Exception:
                        logger.exception("Could not stop live calibration preview %s", pipeline_id)

    # ------------------------------------------------------------------
    # Frontend payload streaming
    # ------------------------------------------------------------------

    def get_latest_tracking_payloads(self) -> list[FrontendTrackingPacket]:
        latest: list[FrontendTrackingPacket] = []
        with self.lock:
            for pipeline in self.pipelines.values():
                packet = pipeline.get_latest_tracking_payload()
                if packet is not None:
                    latest.append(packet)
        return latest

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def pause_unpause_all(self) -> None:
        with self.lock:
            for pipeline in self.pipelines.values():
                pipeline.camera_group.pause_unpause()

    def shutdown(self) -> None:
        with self.lock:
            for pipeline in self.pipelines.values():
                pipeline.shutdown()
            self.pipelines.clear()
            self._calibration_preview_ids.clear()
        logger.info("RealtimePipelineManager: all pipelines shut down")
