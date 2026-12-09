import assert from "node:assert/strict";
import test from "node:test";
import { bridges, cross, findRoute, fusionBalance, fusionDefaults, simulateBooking } from "../frontend/ai-proof-lab-models.mjs";
import { analyzeGraph, confinementSweep, exploreSchedules, extendedFusion, sweepDefaults } from "../frontend/ai-proof-lab-workbench-models.mjs";

test("seven bridges are impossible from every land and removing bridge 5 permits a valid route", () => {
    for (const land of [0, 1, 2, 3]) assert.equal(findRoute(land, bridges), null);
    const remaining = bridges.filter(edge => edge.id !== 5);
    const route = findRoute(1, remaining);
    assert.deepEqual([...route].sort((a, b) => a - b), [1, 2, 3, 4, 6, 7]);
    let land = 1;
    for (const id of route) {
        land = cross(remaining.find(edge => edge.id === id), land);
        assert.notEqual(land, null);
    }
    assert.equal(land, 2);
});

test("stale checks admit conflicting reservations and atomic checks reject one", () => {
    const a = { name: "A", room: 1, start: 540, finish: 600 };
    const b = { name: "B", room: 1, start: 570, finish: 630 };
    assert.equal(simulateBooking([a, b], false).overlap, true);
    assert.deepEqual(simulateBooking([a, b], true).booked, [a]);
    for (const nonconflicting of [{ ...b, room: 2 }, { ...b, start: 600, finish: 660 }]) {
        assert.equal(simulateBooking([a, nonconflicting], true).booked.length, 2);
    }
});

test("fusion gain and electrical breakeven differ", () => {
    const initial = fusionBalance(fusionDefaults);
    assert.equal(initial.gain, 5);
    assert.ok(initial.net < 0);
    assert.ok(fusionBalance({ ...fusionDefaults, time: 3.5 }).net > initial.net);
    const high = fusionBalance({ temp: 20, density: 1.5, time: 5 });
    assert.equal(high.heating, 0);
    assert.equal(high.gain, null);
    assert.ok(high.net > 0);
});

test("Euler parity and connectivity agree with memoized enumeration for all 128 graphs", () => {
    for (let mask = 0; mask < 128; mask++) {
        const edges = bridges.filter(edge => mask & (1 << (edge.id - 1)));
        const result = analyzeGraph(edges);
        assert.equal(result.eulerian, result.routes.some(count => count > 0), `mask ${mask}`);
        for (let start = 0; start < 4; start++) assert.equal(Boolean(findRoute(start, edges)), result.routes[start] > 0);
    }
    const disconnected = analyzeGraph(bridges.filter(edge => [1, 7].includes(edge.id)));
    assert.equal(disconnected.components.length, 2);
    assert.equal(disconnected.eulerian, false);
});

test("enumerates independent action order and exercises optimistic write retry", () => {
    const a = { name: "A", room: 1, start: 540, finish: 600 };
    const b = { name: "B", room: 1, start: 570, finish: 630 };
    const c = { name: "C", room: 1, start: 600, finish: 660 };
    const split = exploreSchedules([a, b], "split");
    assert.equal(split.length, 6);
    assert.equal(split.filter(execution => execution.overlap).length, 4);
    assert.equal(exploreSchedules([a, b, c], "atomic").length, 6);
    for (const protocol of ["atomic", "optimistic"]) {
        const executions = exploreSchedules([a, b, c], protocol);
        assert.ok(executions.every(execution => !execution.overlap));
        assert.ok(executions.every(execution => execution.booked.length > 0));
        if (protocol === "optimistic") assert.ok(executions.some(execution => execution.trace.some(step => /retry/.test(step.text))));
    }
});

test("sweep finds a zero crossing and distinguishes it from alpha balance", () => {
    const sweep = confinementSweep(fusionDefaults, sweepDefaults);
    assert.equal(sweep.alphaBalance, null);
    const time = sweep.gridBreakeven.time;
    assert.ok(time > 4 && time < 5);
    assert.ok(Math.abs(extendedFusion({ ...fusionDefaults, time }, sweepDefaults).net) < 1e-6);
    const withRadiation = confinementSweep(fusionDefaults, { ...sweepDefaults, radiation: 100 });
    assert.equal(withRadiation.gridBreakeven, null);
    assert.equal(withRadiation.samples[0].radiation, 100);
});
