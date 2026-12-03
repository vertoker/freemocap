// Run with esbuild --bundle --platform=node --format=esm, then node the output.
import {configureStore} from '@reduxjs/toolkit';
import {cameraSlice, cameraSelectionToggled, filterVirtualCamerasToggled} from './cameras-slice';
import {detectCameras, camerasConnectOrUpdate} from './cameras-thunks';

const data = new Map<string, string>();
Object.assign(globalThis, {localStorage: {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => data.set(key, value),
    removeItem: (key: string) => data.delete(key),
}});
let detected = [{camera_id: 'webcam', index: 0, name: 'Webcam'}, {camera_id: 'obs', index: 1, name: 'OBS Virtual Camera'}];
let sent: Record<string, unknown> = {};
let detectUrl = "";
Object.assign(globalThis, {fetch: async (_url: string, options: RequestInit) => {
    if (options.body) {
        sent = JSON.parse(String(options.body)).camera_configs;
        return {ok: true, json: async () => ({camera_configs: sent})};
    }
    detectUrl = String(_url);
    return {ok: true, json: async () => ({cameras: detected})};
}});
const store = configureStore({reducer: {cameras: cameraSlice.reducer}});
await store.dispatch(detectCameras({filterVirtual: false}) as any).unwrap();
if (store.getState().cameras.cameras.find(c => c.id === 'obs')?.selected !== false) throw new Error('New virtual camera was selected automatically');
store.dispatch(cameraSelectionToggled('obs'));
store.dispatch(cameraSelectionToggled('obs'));
detected = [detected[0]];
await store.dispatch(detectCameras({filterVirtual: true}) as any).unwrap();
detected = [{camera_id: 'webcam', index: 0, name: 'Webcam'}, {camera_id: 'obs', index: 1, name: 'OBS Virtual Camera'}];
await store.dispatch(detectCameras({filterVirtual: false}) as any).unwrap();
if (store.getState().cameras.cameras.find(c => c.id === 'obs')?.selected !== false) throw new Error('Filtered-out OBS lost its disabled selection');
await store.dispatch(camerasConnectOrUpdate() as any).unwrap();
if ('obs' in sent || !('webcam' in sent)) throw new Error('Connect did not honor disabled OBS selection');
store.dispatch(cameraSelectionToggled('obs'));
await store.dispatch(camerasConnectOrUpdate() as any).unwrap();
if (!('obs' in sent)) throw new Error('Explicitly selected OBS was omitted from connect');
detected = [detected[0], {...detected[1], index: 4, camera_id: 'obs-new-index'}];
await store.dispatch(detectCameras({filterVirtual: false}) as any).unwrap();
if (store.getState().cameras.cameras.find(c => c.id === 'obs-new-index')?.selected !== false) throw new Error('Virtual camera with a new index was selected automatically');
store.dispatch(filterVirtualCamerasToggled());
await store.dispatch(detectCameras() as any).unwrap();
if (!detectUrl.includes('filter_virtual=false')) throw new Error('Default detection ignored the user virtual camera preference');
console.log('Camera selection persistence test passed');
