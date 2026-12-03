import {useEffect, useState} from 'react';
import {serverUrls} from '@/services';
import {useAppDispatch, useAppSelector} from '@/store';
import type {CharucoBoardConfig} from '@/store/slices/calibration/calibration-types';
import {loadCalibrationToml} from '@/store/slices/calibration/calibration-thunks';
import {calibrationAutoLoadDismissed} from '@/store/slices/calibration/calibration-slice';
import {pipelineConfigUpdated} from '@/store/slices/realtime/realtime-slice';

async function requestFloor(path: string, body: string, signal?: AbortSignal) {
    const response = await fetch(path, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body, signal,
    });
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Floor alignment request failed.');
    return result as {camera_id: string | null; calibration_path?: string};
}

interface Props {
    calibrationPath: string;
    board: CharucoBoardConfig;
    hasCalibratedCamera: boolean;
    floorAligned: boolean;
}

export function CalibrationFloorControl({calibrationPath, board, hasCalibratedCamera, floorAligned}: Props) {
    const dispatch = useAppDispatch();
    const recording = useAppSelector(state => state.connection.cameraGroups.some(group => group.recording_in_progress));
    const realtimeConfig = useAppSelector(state => state.realtime.pipelineConfig);
    const [open, setOpen] = useState(false);
    const [applying, setApplying] = useState(false);
    const [readyCamera, setReadyCamera] = useState<string | null>(null);
    const [appliedCamera, setAppliedCamera] = useState<string | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [previewError, setPreviewError] = useState<string | null>(null);
    const body = JSON.stringify({calibration_path: calibrationPath, fallback_board: board});

    useEffect(() => {
        setReadyCamera(null);
        setPreviewError(null);
        if (!open || !hasCalibratedCamera || recording || applying || appliedCamera) return;
        const controller = new AbortController();
        let timer: ReturnType<typeof setTimeout>;
        const poll = async () => {
            try {
                const result = await requestFloor(serverUrls.endpoints.calibrationPreviewFloor, body, controller.signal);
                if (!controller.signal.aborted) {
                    setReadyCamera(result.camera_id);
                    setPreviewError(null);
                }
            } catch (reason) {
                if (!controller.signal.aborted) {
                    setReadyCamera(null);
                    setPreviewError(reason instanceof Error ? reason.message : String(reason));
                }
            } finally {
                if (!controller.signal.aborted) timer = setTimeout(poll, 750);
            }
        };
        void poll();
        return () => {
            controller.abort();
            clearTimeout(timer);
        };
    }, [appliedCamera, applying, body, hasCalibratedCamera, open, recording]);

    const setFloor = async () => {
        if (applying) return;
        if (recording || !hasCalibratedCamera) {
            setError(recording ? 'Stop recording to set the floor.' : 'Connect a camera from this calibration.');
            return;
        }
        setApplying(true);
        setAppliedCamera(null);
        setError(null);
        try {
            const result = await requestFloor(serverUrls.endpoints.calibrationApplyFloor, body);
            if (!result.calibration_path) throw new Error('The server did not return the saved calibration.');
            dispatch(calibrationAutoLoadDismissed(null));
            if (realtimeConfig.aggregator_config.calibration_toml_path === calibrationPath) {
                dispatch(pipelineConfigUpdated({...realtimeConfig, aggregator_config: {
                    ...realtimeConfig.aggregator_config, calibration_toml_path: result.calibration_path,
                }}));
            }
            const loaded = await dispatch(loadCalibrationToml({path: result.calibration_path, force: true})).unwrap();
            if (!loaded) throw new Error('The floor was saved, but the updated calibration could not be loaded.');
            setAppliedCamera(result.camera_id);
        } catch (reason) {
            setError(reason instanceof Error ? reason.message : String(reason));
        } finally {
            setApplying(false);
        }
    };

    let status = 'Lay the board flat where a calibrated camera can see every corner.';
    if (!hasCalibratedCamera) status = 'Connect a camera from this calibration.';
    else if (recording) status = 'Stop recording to set the floor.';
    else if (applying) status = 'Setting floor…';
    else if (error) status = error;
    else if (previewError) status = previewError;
    else if (appliedCamera) status = `Floor set from camera ${appliedCamera}. You can lift the board.`;
    else if (readyCamera) status = `Camera ${readyCamera} has a usable board view.`;

    return <details className="calibration-floor" onToggle={event => {
        setOpen(event.currentTarget.open);
        setError(null);
        setAppliedCamera(null);
    }}>
        <summary className="calibration-floor-summary">
            <strong>Floor alignment</strong>
            <span className="calibration-floor-badge" data-state={floorAligned || appliedCamera ? 'success' : undefined}>
                {floorAligned || appliedCamera ? 'Floor set' : 'Floor not set'}
            </span>
        </summary>
        <div className="calibration-floor-body">
            <p className="calibration-floor-feedback" data-warning={!!(error || previewError) || undefined} role="status">{status}</p>
            <button type="button" className="calibration-floor-action" onClick={setFloor} disabled={applying}>
                Set floor from board
            </button>
        </div>
    </details>;
}
