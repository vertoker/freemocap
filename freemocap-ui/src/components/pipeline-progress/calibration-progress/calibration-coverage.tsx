import {useEffect, useState} from 'react';
import {useAppSelector} from '@/store/hooks';
import {coverageComponents, coverageRows, floorTrack} from '@/store/slices/calibration/calibration-coverage';

export function CalibrationCoverage() {
    const coverage = useAppSelector(state => state.calibration.coverage);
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

    let floor = 'Floor · Waiting for two cameras to see the same board corners';
    if (!coverage.floorEnabled) floor = 'Floor · Disabled in calibration settings';
    else if (coverage.floorReady) floor = 'Floor · You can lift the board';
    else if (track) {
        const seconds = Math.min(4, (track.lastSeen - track.start) / 1000).toFixed(1);
        floor = `Floor · Hold the board still · ${seconds} / 4 s · ${track.label}`;
    }

    let coverageStatus = 'Waiting for at least two cameras';
    if (ready) coverageStatus = 'All cameras are connected by pairs at the target';
    else if (components.length > 1) {
        const groups = components.map(component => component.join(' + ')).join(' | ');
        coverageStatus = `More shared frames needed between groups: ${groups}`;
    }

    return <section className="calibration-coverage">
        <strong>Shared ChArUco frames</strong>
        <p className={coverage.floorReady ? 'coverage-ready' : ''} role="status">{floor}</p>
        <p className={ready ? 'coverage-ready' : ''}>{coverageStatus}</p>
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
