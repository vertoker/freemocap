import type {CharucoBoardConfig} from './calibration-types';

export interface Point { id: number; x: number; y: number }
export interface Observation { metadata: { n_charuco_detected: number; image_width?: number; image_height?: number }; charuco_corners: Point[] }
interface Pair { count: number; lastSeen: number }
interface Track { left: Point[]; right: Point[]; start: number; lastSeen: number; frames: number; label: string }
export interface FloorCandidate {
    camera_name: string;
    frame_index: number;
    image_size: [number, number];
    corners: Point[];
    seenAt: number;
    imageArea: number;
}
interface Group { cameraIds: string[]; lastFrame: number | null; pairs: Record<string, Pair>; tracks: Record<string, Track>; floorCandidate?: FloorCandidate }
export interface Coverage { target: number; floorEnabled: boolean; floorReady: boolean; floorDeadline: number; groups: Record<string, Group>; received: number; skipped: number; board?: CharucoBoardConfig; floorReference?: FloorCandidate; floorCaptureMissed?: boolean }
const INITIAL_FLOOR_WINDOW_MS = 10_000;
const VISIBILITY_TIMEOUT_MS = 450;
const key = (left: string, right: string) => JSON.stringify([left, right]);
export function createCoverage(target: number, floorEnabled: boolean, groups: Record<string, string[]>, startedAt = 0, board?: CharucoBoardConfig): Coverage {
    const result: Coverage = {target: Number.isSafeInteger(target) && target > 0 ? target : 200, floorEnabled, floorReady: false, floorDeadline: startedAt + INITIAL_FLOOR_WINDOW_MS, groups: {}, received: 0, skipped: 0, board};
    for (const [id, ids] of Object.entries(groups)) result.groups[id] = {cameraIds: [...new Set(ids)].sort(), lastFrame: null, pairs: {}, tracks: {}};
    return result;
}
export function addCoverageGroups(state: Coverage, groups: Record<string, string[]>): void {
    for (const [id, ids] of Object.entries(groups)) {
        const group: Group = state.groups[id] ?? {cameraIds: [], lastFrame: null, pairs: {}, tracks: {}};
        group.cameraIds = [...new Set([...group.cameraIds, ...ids])].sort();
        state.groups[id] = group;
    }
}
function valid(points: Point[]): Point[] {
    return [...new Map(points.filter(p => Number.isInteger(p.id) && Number.isFinite(p.x) && Number.isFinite(p.y)).map(p => [p.id, p])).values()];
}
function plane(points: Point[]): boolean {
    const origin = points[0];
    if (!origin) return false;
    let dx = 0, dy = 0;
    for (const p of points) if ((p.x-origin.x)**2 + (p.y-origin.y)**2 > dx*dx + dy*dy) { dx = p.x-origin.x; dy = p.y-origin.y; }
    const length = Math.hypot(dx, dy);
    return length > 0 && points.some(p => Math.abs(dx*(p.y-origin.y)-dy*(p.x-origin.x)) > 2*length);
}
function stationary(current: Point[], reference: Point[]): boolean {
    const distances = current.map((p, i) => Math.hypot(p.x-reference[i].x, p.y-reference[i].y)).sort((a,b) => a-b);
    return distances[Math.floor(distances.length / 2)] <= 3;
}

export function selectFloorCandidate(state: Coverage, now: number): FloorCandidate | undefined {
    return Object.values(state.groups).flatMap(group => group.floorCandidate ?? [])
        .filter(candidate => now - candidate.seenAt < VISIBILITY_TIMEOUT_MS)
        .sort((a, b) => b.imageArea - a.imageArea)[0];
}

export function captureFloorReference(state: Coverage, now: number): void {
    const candidate = selectFloorCandidate(state, now);
    state.floorCaptureMissed = !candidate;
    if (candidate) {
        state.floorReference = {
            ...candidate,
            image_size: [...candidate.image_size],
            corners: candidate.corners.map(point => ({...point})),
        };
    }
}

function findCompleteBoard(ids: string[], overlays: Record<string, Observation>, board: CharucoBoardConfig,
                           frame: number, now: number): FloorCandidate | undefined {
    const expected = (board.squares_x - 1) * (board.squares_y - 1);
    if (expected < 4) return undefined;
    let best: FloorCandidate | undefined;
    for (const id of ids) {
        const observation = overlays[id];
        if (observation?.metadata.n_charuco_detected !== expected) continue;
        const {image_width: width, image_height: height} = observation.metadata;
        if (!width || !height) continue;
        const corners = valid(observation.charuco_corners);
        if (corners.length !== expected || !plane(corners) || corners.some(point =>
            point.id < 0 || point.id >= expected || point.x < 0 || point.y < 0 || point.x >= width || point.y >= height)) continue;
        const xs = corners.map(point => point.x), ys = corners.map(point => point.y);
        const imageArea = (Math.max(...xs) - Math.min(...xs)) * (Math.max(...ys) - Math.min(...ys));
        if (!best || imageArea > best.imageArea) {
            best = {camera_name: id, frame_index: frame, image_size: [width, height], corners, seenAt: now, imageArea};
        }
    }
    return best;
}

export function acceptCoverageFrame(state: Coverage, groupId: string, frame: number, overlays: Record<string, Observation> | null | undefined, now: number): void {
    if (!Number.isSafeInteger(frame) || !overlays || !state.groups[groupId]) return;
    const group = state.groups[groupId];
    if (group.lastFrame !== null && frame <= group.lastFrame) return;
    if (group.lastFrame !== null) state.skipped += frame - group.lastFrame - 1;
    group.lastFrame = frame; state.received++;
    const ids = group.cameraIds;
    if (state.board) group.floorCandidate = findCompleteBoard(ids, overlays, state.board, frame, now);
    for (let i=0; i<ids.length; i++) for (const rightId of ids.slice(i+1)) {
        const leftId = ids[i], leftObs = overlays[leftId], rightObs = overlays[rightId], pairKey = key(leftId, rightId);
        if (!leftObs || !rightObs) continue;
        if (leftObs.metadata?.n_charuco_detected >= 6 && rightObs.metadata?.n_charuco_detected >= 6) {
            const pair = group.pairs[pairKey] ?? {count: 0, lastSeen: now};
            pair.count++; pair.lastSeen = now; group.pairs[pairKey] = pair;
        }
        if (!state.floorEnabled || state.floorReady || now >= state.floorDeadline) continue;
        const left = valid(leftObs.charuco_corners ?? []), right = valid(rightObs.charuco_corners ?? []);
        const rightById = new Map(right.map(p => [p.id, p]));
        const commonLeft = left.filter(p => rightById.has(p.id));
        const commonRight = commonLeft.map(p => rightById.get(p.id)!);
        if (commonLeft.length < 4 || !plane(commonLeft) || !plane(commonRight)) continue;
        const previous = group.tracks[pairKey];
        if (previous && now - previous.lastSeen <= 450) {
            const leftRef = new Map(previous.left.map(p => [p.id,p]));
            const rightRef = new Map(previous.right.map(p => [p.id,p]));
            const currentLeft = commonLeft.filter(p => leftRef.has(p.id) && rightRef.has(p.id));
            const currentRight = currentLeft.map(p => rightById.get(p.id)!);
            if (currentLeft.length >= 4 && plane(currentLeft) && plane(currentRight) && stationary(currentLeft, currentLeft.map(p => leftRef.get(p.id)!)) && stationary(currentRight, currentLeft.map(p => rightRef.get(p.id)!))) {
                previous.lastSeen = now; previous.frames++;
                if (now - previous.start >= 4000 && previous.frames >= 20) state.floorReady = true;
                continue;
            }
        }
        group.tracks[pairKey] = {left: commonLeft, right: commonRight, start: now, lastSeen: now, frames: 1, label: `${leftId} ↔ ${rightId}`};
    }
}
export function coverageRows(state: Coverage, now: number) {
    return Object.entries(state.groups).flatMap(([groupId, group]) => group.cameraIds.flatMap((left, i) => group.cameraIds.slice(i+1).map(right => {
        const pair = group.pairs[key(left,right)];
        return {groupId, left, right, count: pair?.count ?? 0, visible: !!pair && now - pair.lastSeen < 450};
    })));
}
export function coverageComponents(state: Coverage): string[][] {
    const ids = [...new Set(Object.values(state.groups).flatMap(g => g.cameraIds))];
    const components = ids.map(id => [id]);
    for (const row of coverageRows(state, 0)) {
        if (row.count < state.target) continue;
        const a = components.find(c => c.includes(row.left))!, b = components.find(c => c.includes(row.right))!;
        if (a !== b) { a.push(...b); components.splice(components.indexOf(b), 1); }
    }
    return components;
}
export function floorTrack(state: Coverage, now: number): Track | undefined {
    return Object.values(state.groups).flatMap(g => Object.values(g.tracks)).filter(t => now - t.lastSeen <= 450).sort((a,b) => a.start-b.start)[0];
}
