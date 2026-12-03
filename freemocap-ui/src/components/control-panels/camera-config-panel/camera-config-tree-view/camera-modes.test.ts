import {resolutionOptions, frameRateOptions} from './camera-modes';
const modes = [
    {width: 1280, height: 720, min_fps: 24, max_fps: 30, format: 'mjpeg'},
    {width: 720, height: 1280, min_fps: 24, max_fps: 30, format: 'mjpeg'},
    {width: 3840, height: 2160, min_fps: 24, max_fps: 60000 / 1001, format: 'h264'},
];
const assert = (condition: boolean, message: string) => { if (!condition) throw new Error(message); };
assert(resolutionOptions(modes).some(o => o.width === 720 && o.height === 1280), 'advertised portrait mode missing');
assert(resolutionOptions([]).some(o => o.width === 1280 && o.height === 720), 'fallback missing');
const fps = frameRateOptions(modes, {width: 3840, height: 2160});
assert(fps.includes(24) && fps.includes(60000 / 1001), 'advertised range edges missing');
assert(!fps.includes(60), 'unsupported frame rate offered');
assert(!frameRateOptions(modes, {width: 1280, height: 720}).includes(50), 'other resolution frame rate offered');
assert(frameRateOptions([], {width: 1280, height: 720}).includes(30), 'fallback frame rate missing');
console.log('Camera mode options test passed');
