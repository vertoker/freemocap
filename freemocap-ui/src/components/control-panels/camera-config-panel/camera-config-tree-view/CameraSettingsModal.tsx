import React, {useEffect, useRef, useState} from 'react';
import ReactDOM from 'react-dom';
import {useTranslation} from 'react-i18next';
import {useAppDispatch, useAppSelector} from '@/store';
import {cameraDesiredConfigUpdated, configCopiedToAll, savedSettingsCleared} from '@/store/slices/cameras/cameras-slice';
import {camerasConnectOrUpdate} from '@/store/slices/cameras/cameras-thunks';
import {selectCameras} from '@/store/slices/cameras';
import {
    Camera,
    CameraConfig,
    ExposureMode,
    ROTATION_DEGREE_LABELS,
    ROTATION_OPTIONS,
    RotationValue,
} from '@/store/slices/cameras/cameras-types';
import ButtonSm from '@/components/ui-components/ButtonSm';
import IconButton from '@/components/ui-components/IconButton';
import NameDropdownSelector from '@/components/ui-components/NameDropdownSelector';
import {Row} from '@/components/ui-components/Row';
import SegmentedControl from '@/components/ui-components/SegmentedControl';
import ValueSelector from '@/components/ui-components/ValueSelector';
import {serverUrls} from '@/constants/server-urls';
import {type CameraMode, validModes, resolutionOptions, frameRateOptions} from './camera-modes';
interface CameraSettingsModalProps {
    camera: Camera;
    initialPos: {top: number; left: number};
    onClose: () => void;
}

const EXPOSURE_MIN = -13;
const EXPOSURE_MAX = -4;

export const CameraSettingsModal: React.FC<CameraSettingsModalProps> = ({camera, initialPos, onClose}) => {
    const {t} = useTranslation();
    const dispatch = useAppDispatch();
    const allCameras = useAppSelector(selectCameras);
    const otherCamerasCount = allCameras.length - 1;
    const [pos, setPos] = useState(initialPos);
    const modalRef = useRef<HTMLDivElement>(null);
    const [modes, setModes] = useState<CameraMode[]>([]);

    useEffect(() => {
        const controller = new AbortController();
        setModes([]);
        fetch(`${serverUrls.getHttpUrl()}/freemocap/camera/${encodeURIComponent(camera.id)}/modes`, {signal: controller.signal})
            .then(response => response.ok ? response.json() : null)
            .then(data => { if (!controller.signal.aborted) setModes(validModes(data?.modes)); })
            .catch(() => { if (!controller.signal.aborted) setModes([]); });
        return () => controller.abort();
    }, [camera.id]);

    useEffect(() => {
        const handleKey = (e: KeyboardEvent) => {
            if (e.key === 'Escape') onClose();
        };
        window.addEventListener('keydown', handleKey);
        return () => window.removeEventListener('keydown', handleKey);
    }, [onClose]);

    useEffect(() => {
        const handleClickOutside = (e: MouseEvent) => {
            if (modalRef.current && !modalRef.current.contains(e.target as Node)) onClose();
        };
        document.addEventListener('mousedown', handleClickOutside);
        return () => document.removeEventListener('mousedown', handleClickOutside);
    }, [onClose]);

    const handleConfigChange = (patch: Partial<CameraConfig>) => {
        dispatch(cameraDesiredConfigUpdated({cameraId: camera.id, config: {...camera.desiredConfig, ...patch}}));
    };

    const config = camera.desiredConfig;
    const resolutions = resolutionOptions(modes);
    const currentSize = `${config.resolution.width}x${config.resolution.height}`;
    const sizes = resolutions.some(r => `${r.width}x${r.height}` === currentSize) ? resolutions : [...resolutions, config.resolution];
    const rates = frameRateOptions(modes, config.resolution);
    const currentFps = config.framerate > 0 ? config.framerate : -1;
    const fpsOptions = currentFps > 0 && !rates.includes(currentFps) ? [...rates, currentFps].sort((a, b) => a - b) : rates;
    const isManual = config.exposure_mode === 'MANUAL';
    const targetFps = config.framerate > 0 ? config.framerate : 30;
    const exposureLimit = -Math.ceil(Math.log2(targetFps));
    const windowsCapture = window.electronAPI?.platform === 'win32';
    const maxExposure = windowsCapture ? Math.min(EXPOSURE_MAX, exposureLimit) : EXPOSURE_MAX;

    return ReactDOM.createPortal(
        <div
            ref={modalRef}
            className="camera-settings-container draggable fit-content reveal slide-down camera-settings-modal modal border-1 border-black elevated-sharp flex flex-col p-1 bg-dark br-2 fadeIn gap-1 z-2"
            // style={{position: 'fixed', top: pos.top, left: pos.left, zIndex: 300}}
            onClick={e => e.stopPropagation()}
        >
            <div className="fit-content flex flex-col right-0 p-2 gap-1 bg-middark br-1 z-1">
                {/* Header */}
                <div className="subaction-header-container justify-content-space-between gap-1 br-1 flex items-center h-25 p-1">
                    <p className="text-nowrap text-left bg-md text-darkgray">Camera settings</p>
                    <div className="flex flex-row gap-1">
                        <ButtonSm
                            text={
                                otherCamerasCount > 0
                                    ? `Copy to ${otherCamerasCount} other${otherCamerasCount > 1 ? 's' : ''}`
                                    : 'No other cameras'
                            }
                            iconClass="copyover-icon"
                            buttonType={otherCamerasCount === 0 ? 'disabled' : ''}
                            onClick={() => {
                                if (otherCamerasCount > 0) dispatch(configCopiedToAll(camera.id));
                            }}
                        />
                    </div>
                </div>

                {/* Rotate */}
                <Row label="Rotate">
                    <SegmentedControl
                        options={ROTATION_OPTIONS.map((o: RotationValue) => ({
                            label: ROTATION_DEGREE_LABELS[o],
                            value: String(o),
                        }))}
                        value={String(config.rotation ?? -1)}
                        onChange={v => handleConfigChange({rotation: Number(v) as RotationValue})}
                        size="sm"
                        className="segmented-control-sm bg-darkgray"
                    />
                </Row>

                {/* Resolution */}
                <Row label="Resolution">
                    <select className="input-field text md" value={currentSize} onChange={event => {
                        const [width, height] = event.target.value.split('x').map(Number);
                        handleConfigChange({resolution: {width, height}});
                    }}>
                        {sizes.map(size => <option key={`${size.width}x${size.height}`} value={`${size.width}x${size.height}`}>
                            {size.width} × {size.height}
                        </option>)}
                    </select>
                </Row>
                <Row label="Frame rate">
                    <select className="input-field text md" value={currentFps} onChange={event => handleConfigChange({framerate: Number(event.target.value)})}>
                        <option value={-1}>Auto (30 FPS)</option>
                        {fpsOptions.map(fps => <option key={fps} value={fps}>{Number(fps.toFixed(2))} FPS</option>)}
                    </select>
                </Row>

                {/* Exposure mode */}
                <Row label="Exposure">
                    <NameDropdownSelector
                        options={['Manual', 'Auto', 'Recommend']}
                        initialValue={
                            config.exposure_mode === 'MANUAL' ? 'Manual' :
                            config.exposure_mode === 'AUTO' ? 'Auto' : 'Recommend'
                        }
                        onChange={v => {
                            const modeMap: Record<string, ExposureMode> = {
                                Manual: 'MANUAL',
                                Auto: 'AUTO',
                                Recommend: 'RECOMMEND',
                            };
                            handleConfigChange({exposure_mode: modeMap[v]});
                        }}
                    />
                </Row>

                {/* Exposure value — only when manual */}
                {isManual && (
                    <Row label="Change exposure" indent>
                        <ValueSelector
                            value={Math.max(EXPOSURE_MIN, Math.min(maxExposure, config.exposure ?? -7))}
                            min={EXPOSURE_MIN}
                            max={maxExposure}
                            unit=""
                            onChange={v => handleConfigChange({exposure: v})}
                        />
                    </Row>
                )}
                {isManual && maxExposure < EXPOSURE_MAX && (
                    <p className="text sm">
                        {t("exposureFramerateLimit", {fps: targetFps, limit: maxExposure})}
                    </p>
                )}
                {isManual && !windowsCapture && config.exposure > exposureLimit && (
                    <p className="text sm" role="status">
                        {t("exposureFramerateWarning", {fps: targetFps, limit: exposureLimit})}
                    </p>
                )}

                {/* Footer */}
                <div className="flex flex-row gap-1 pt-1">
                    <button
                        className="button sm br-1 flex-1"
                        style={{background: 'var(--color-text-primary)', color: 'var(--color-bg-primary)'}}
                        onClick={() => dispatch(camerasConnectOrUpdate())}
                        title="Update camera settings"
                    >
                        <p className="text md" style={{color: 'var(--color-bg-primary)'}}>Update Settings</p>
                    </button>
                    <IconButton
                        icon="clear-icon"
                        className="icon-size-25 gap-1 sm fit-content flex-inline text-left items-center"
                        onClick={() => dispatch(savedSettingsCleared())}
                        title="Reset all cameras to default settings"
                    />
                </div>
            </div>
        </div>,
        document.body,
    );
};
