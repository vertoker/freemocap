export interface CameraMode { width: number; height: number; min_fps: number; max_fps: number; format: string }
const fallbackSizes = [{width: 640, height: 480}, {width: 1280, height: 720}, {width: 1920, height: 1080}];
const fallbackRates = [15, 24, 25, 30, 50, 60];
export function validModes(value: unknown): CameraMode[] {
    if (!Array.isArray(value)) return [];
    return value.filter((mode): mode is CameraMode => mode && Number.isInteger(mode.width) && mode.width > 0 && Number.isInteger(mode.height) && mode.height > 0 && Number.isFinite(mode.min_fps) && Number.isFinite(mode.max_fps) && mode.min_fps > 0 && mode.max_fps >= mode.min_fps && typeof mode.format === 'string');
}
export function resolutionOptions(modes: CameraMode[]): {width: number; height: number}[] {
    const sizes = modes.length ? modes : fallbackSizes;
    return [...new Map(sizes.map(m => [`${m.width}x${m.height}`, {width: m.width, height: m.height}])).values()];
}
export function frameRateOptions(modes: CameraMode[], size: {width: number; height: number}): number[] {
    const matching = modes.filter(m => m.width === size.width && m.height === size.height);
    if (!matching.length) return fallbackRates;
    const rates = matching.flatMap(m => [m.min_fps, m.max_fps, ...fallbackRates.filter(f => f >= m.min_fps && f <= m.max_fps)]);
    return [...new Set(rates)].sort((a, b) => a - b);
}
