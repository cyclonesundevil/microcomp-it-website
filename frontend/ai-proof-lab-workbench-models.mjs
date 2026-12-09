import { bridges, compatible, cross, fusionPlasma } from "./ai-proof-lab-models.mjs";

export function analyzeGraph(edges) {
    const vertices = [0, 1, 2, 3];
    const adjacent = vertices.map(vertex => edges.filter(edge => cross(edge, vertex) !== null));
    const degrees = adjacent.map(neighbors => neighbors.length);
    const odd = vertices.filter(vertex => degrees[vertex] % 2 === 1);
    const unvisited = new Set(vertices.filter(vertex => degrees[vertex] > 0));
    const components = [];
    for (const vertex of unvisited) {
        const component = [vertex];
        unvisited.delete(vertex);
        for (const current of component) {
            for (const edge of adjacent[current]) {
                const next = cross(edge, current);
                if (unvisited.delete(next)) component.push(next);
            }
        }
        components.push(component);
    }
    const memo = new Map();
    const mask = edges.reduce((value, edge) => value | (1 << (edge.id - 1)), 0);
    function trails(vertex, remaining) {
        if (!remaining) return 1;
        const key = remaining * vertices.length + vertex;
        if (!memo.has(key)) {
            let count = 0;
            for (const edge of adjacent[vertex]) {
                const bit = 1 << (edge.id - 1);
                if (remaining & bit) count += trails(cross(edge, vertex), remaining ^ bit);
            }
            memo.set(key, count);
        }
        return memo.get(key);
    }
    const routes = vertices.map(vertex => trails(vertex, mask));
    return {
        degrees, odd, components, routes, states: memo.size,
        eulerian: components.length <= 1 && (odd.length === 0 || odd.length === 2),
        bits: mask.toString(2).padStart(bridges.length, "0"),
    };
}

export function exploreSchedules(requests, strategy) {
    const cases = [];
    const overlaps = booked => booked.some((a, index) => booked.slice(index + 1).some(b => !compatible(a, b)));
    function visit(progress, booked, snapshots, trace, version) {
        if (progress.every(stage => stage === 2)) {
            cases.push({ trace, booked, overlap: overlaps(booked) });
            return;
        }
        requests.forEach((request, index) => {
            const nextStages = [...progress];
            const nextReads = [...snapshots];
            const stage = progress[index];
            if (stage === 2) return;
            const fits = booked.every(other => compatible(request, other));
            const action = (text, additions = []) => visit(
                nextStages, [...booked, ...additions], nextReads,
                [...trace, { request: request.name, text, version: version + additions.length }],
                version + additions.length,
            );
            if (strategy === "atomic") {
                nextStages[index] = 2;
                action(fits ? "Atomic check and commit" : "Atomic check declines", fits ? [request] : []);
            } else if (stage === 0) {
                nextReads[index] = { version, fits };
                // A rejected check writes nothing. Only a positive read can reach commit.
                nextStages[index] = fits || strategy === "split" ? 1 : 2;
                action(fits ? "Reads available" : "Reads a conflict");
            } else {
                const snapshot = snapshots[index];
                if (strategy === "optimistic" && snapshot.version !== version) {
                    nextStages[index] = 0;
                    action(`Version ${snapshot.version} → ${version}; retry the read`);
                } else {
                    nextStages[index] = 2;
                    action(snapshot.fits ? "Commits from its snapshot" : "Declines from its snapshot", snapshot.fits ? [request] : []);
                }
            }
        });
    }
    visit(requests.map(() => 0), [], requests.map(() => null), [], 0);
    return cases;
}

export const sweepDefaults = { conversion: 0.35, heaterEfficiency: 0.45, fixedLoad: 75, recovery: 0.9, radiation: 0 };

export function extendedFusion(inputs, plant) {
    const { power, alphaHeating: alpha, loss: transport } = fusionPlasma(inputs);
    // A reference radiative loss, scaled as n²√T for this exercise.
    const radiation = plant.radiation * inputs.density ** 2 * Math.sqrt(inputs.temp / 15);
    const deficit = transport + radiation - alpha;
    const external = Math.max(0, deficit);
    const generated = plant.conversion * plant.recovery * (power + external);
    const draw = plant.fixedLoad + external / plant.heaterEfficiency;
    return {
        power, alpha, transport, radiation, deficit, external, heating: external,
        electric: generated, consumed: draw, net: generated - draw,
        gain: external > 0 ? power / external : null,
        triple: inputs.density * inputs.temp * inputs.time,
    };
}

export function confinementSweep(inputs, plant, min = 1, max = 5) {
    const at = time => extendedFusion({ ...inputs, time }, plant);
    const samples = Array.from({ length: 81 }, (_, i) => {
        const time = min + (max - min) * i / 80;
        return { time, ...at(time) };
    });
    function crossing(read, predicate) {
        let first = min;
        let last = max;
        if (predicate(read(at(first)))) return { time: first, boundary: true };
        if (!predicate(read(at(last)))) return null;
        for (let step = 0; step < 35; step++) {
            const mid = (first + last) / 2;
            if (predicate(read(at(mid)))) last = mid;
            else first = mid;
        }
        return { time: last, boundary: false };
    }
    return {
        samples,
        gridBreakeven: crossing(state => state.net, value => value >= 0),
        alphaBalance: crossing(state => state.deficit, value => value <= 0),
    };
}
