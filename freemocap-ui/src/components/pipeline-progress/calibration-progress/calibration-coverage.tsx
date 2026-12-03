import {useEffect, useState} from 'react';
import {useAppDispatch, useAppSelector} from '@/store/hooks';
import {coverageComponents, coverageRows, floorTrack, selectFloorCandidate} from '@/store/slices/calibration/calibration-coverage';
import {floorReferenceSelected} from '@/store/slices/calibration/calibration-slice';

export function CalibrationCoverage() {
    const coverage = useAppSelector(state => state.calibration.coverage);
    const isStopping = useAppSelector(state => state.calibration.isLoading);
    const dispatch = useAppDispatch();
    const [now, setNow] = useState(() => performance.now());
    useEffect(() => {
        const timer = window.setInterval(() => setNow(performance.now()), 150);
        return () => window.clearInterval(timer);
    }, []);
    if (!coverage) return null;
    const rows = coverageRows(coverage, now);
    const components = coverageComponents(coverage);
    const ready = components.length === 1 && components[0].length >= 2;
    const track = floorTrack(coverage, now);
    const floorReference = coverage.floorReference;
    const floorCandidate = selectFloorCandidate(coverage, now);
    const captureMissed = coverage.floorCaptureMissed && !floorCandidate;

    let floor = 'Lay the board flat where one camera has a clear, large view.';
    if (captureMissed) {
        floor = floorReference ? 'No usable board view. Previous reference kept.' : 'No camera sees enough well-spread corners. Move the board closer and try again.';
    }
    else if (floorReference) floor = `Camera ${floorReference.camera_name} captured the board. You can lift it.`;
    else if (floorCandidate) floor = `Camera ${floorCandidate.camera_name} sees enough board corners.`;
    else if (coverage.floorEnabled && coverage.floorReady) floor = 'Initial board pose captured. You can lift the board.';
    else if (coverage.floorEnabled && track) {
        const seconds = Math.min(4, (track.lastSeen - track.start) / 1000).toFixed(1);
        floor = `Floor · Hold the board still · ${seconds} / 4 s · ${track.label}`;
    }

    let coverageStatus = 'Waiting for at least two cameras';
    if (ready) coverageStatus = 'All cameras are connected by pairs at the target';
    else if (components.length > 1) {
        coverageStatus = `More shared frames needed to connect ${components.length} camera groups.`;
    }

    return <section className="calibration-coverage">
        <div className="calibration-floor">
            <div className="calibration-floor-header">
                <strong>Floor alignment</strong>
                {floorReference && <span className="calibration-floor-badge" data-state="success">Reference captured</span>}
                {!floorReference && floorCandidate && <span className="calibration-floor-badge">Board ready</span>}
            </div>
            <p className="calibration-floor-feedback" data-warning={captureMissed || undefined} role="status">{floor}</p>
            <button type="button" className="calibration-floor-action" disabled={isStopping}
                onClick={() => dispatch(floorReferenceSelected(performance.now()))}>
                Set floor from board
            </button>
        </div>
        <div className="calibration-coverage-heading">
            <strong>Shared ChArUco frames</strong>
            <p className={ready ? 'coverage-ready' : ''}>{coverageStatus}</p>
        </div>
        <div className="calibration-coverage-list">
            <table>
                <thead><tr><th>Cameras</th><th>Board</th><th>Frames</th></tr></thead>
                <tbody>
                    {rows.map(row => (
                        <tr key={JSON.stringify([row.groupId, row.left, row.right])}
                            className={row.visible ? 'coverage-ready' : ''}>
                            <td>{row.left} ↔ {row.right}</td>
                            <td>{row.visible ? 'Visible' : '—'}</td>
                            <td>{row.count} / {coverage.target}</td>
                        </tr>
                    ))}
                </tbody>
            </table>
        </div>
        <small>
            ≥6 corners per camera in the same frame · tracking frames {coverage.received}
            {coverage.skipped > 0 && ` · skipped by live tracking ${coverage.skipped}`}
        </small>
    </section>;
}
