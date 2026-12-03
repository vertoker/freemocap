// offscreen-renderer.worker.ts
//
// Per-camera module Web Worker that owns one camera's display <canvas> (via
// OffscreenCanvas) AND composites that camera's 2D overlay. Each camera has its
// own worker, so overlay compositing runs in PARALLEL across cameras instead of
// serializing in the single decode worker. The decode worker now returns raw
// bitmaps; this worker draws the CharUco / skeleton overlay on top before display.

import { OverlayManager } from "@/services/server/server-helpers/image-overlay/overlay-renderer-factory";
import type { CharucoObservation } from "@/services/server/server-helpers/image-overlay/charuco-types";
import type { SkeletonObservation } from "@/services/server/server-helpers/image-overlay/skeleton-types";
import type { TrackedObjectDefinition } from "@/services/server/server-helpers/tracked-object-definition";

// tsconfig uses the DOM lib (no WebWorker lib); cast self for postMessage.
const workerScope = self as unknown as Worker;

const OVERLAY_STALE_MS = 500;

let offscreenCanvas: OffscreenCanvas | null = null;
let ctx: ImageBitmapRenderingContext | null = null;

let pendingFrame: ImageBitmap | null = null;
let renderScheduled = false;

// This worker handles exactly one camera, so a single OverlayManager + a single
// latest observation per type is all the state it needs.
const overlayManager = new OverlayManager();
let latestCharuco: CharucoObservation | null = null;
let latestSkeleton: SkeletonObservation | null = null;
let lastCharucoTime = 0;
let lastSkeletonTime = 0;

interface InitMessage { type: "init"; canvas: OffscreenCanvas; }
interface FrameMessage { type: "frame"; bitmap: ImageBitmap; }
interface OverlaysMessage {
    type: "overlays";
    charuco: CharucoObservation | null;
    skeleton: SkeletonObservation | null;
}
interface SchemaMessage {
    type: "schema";
    schemas: Record<string, TrackedObjectDefinition>;
    activeId: string | null;
}
type InboundMessage = InitMessage | FrameMessage | OverlaysMessage | SchemaMessage;

self.addEventListener("message", (event: MessageEvent) => {
    const msg = event.data as InboundMessage;
    switch (msg.type) {
        case "init":
            offscreenCanvas = msg.canvas;
            ctx = offscreenCanvas.getContext("bitmaprenderer");
            workerScope.postMessage({ type: "initialized" });
            break;
        case "frame":
            handleFrame(msg.bitmap);
            break;
        case "overlays":
            // null means "no update this message" (not "clear") — staleness evicts.
            if (msg.charuco !== null) {
                latestCharuco = msg.charuco;
                lastCharucoTime = performance.now();
            }
            if (msg.skeleton !== null) {
                latestSkeleton = msg.skeleton;
                lastSkeletonTime = performance.now();
            }
            break;
        case "schema":
            overlayManager.setTrackerSchemas(msg.schemas, msg.activeId ?? undefined);
            break;
    }
});

function handleFrame(bitmap: ImageBitmap): void {
    const now = performance.now();
    if (now - lastCharucoTime > OVERLAY_STALE_MS) latestCharuco = null;
    if (now - lastSkeletonTime > OVERLAY_STALE_MS) latestSkeleton = null;
    const boardMarkersVisible = latestCharuco && (latestCharuco.charuco_corners.length > 0 || latestCharuco.aruco_markers.length > 0);
    const charucoObs = boardMarkersVisible ? latestCharuco : null;
    const skeletonObs = latestSkeleton;

    if (charucoObs || skeletonObs) {
        overlayManager.processFrame("", bitmap, charucoObs, skeletonObs)
            .then(setPending)
            .catch((err) => {
                bitmap.close();
                console.error("Overlay composite error", err);
            });
    } else {
        setPending(bitmap);
    }
}

function setPending(bitmap: ImageBitmap): void {
    // Frame-dropping: keep only the latest. Close any frame this supersedes.
    if (pendingFrame) pendingFrame.close();
    pendingFrame = bitmap;
    scheduleRender();
}

function scheduleRender(): void {
    if (!renderScheduled) {
        renderScheduled = true;
        requestAnimationFrame(renderLoop);
    }
}

function renderLoop(): void {
    renderScheduled = false;
    if (!pendingFrame || !ctx || !offscreenCanvas) return;

    const frame = pendingFrame;
    pendingFrame = null;

    // Match canvas size to the frame (handles rotation / resolution changes).
    if (offscreenCanvas.width !== frame.width || offscreenCanvas.height !== frame.height) {
        offscreenCanvas.width = frame.width;
        offscreenCanvas.height = frame.height;
    }

    // transferFromImageBitmap detaches (consumes) the bitmap.
    ctx.transferFromImageBitmap(frame);

    // If another frame arrived while rendering, keep going.
    if (pendingFrame) scheduleRender();
}
