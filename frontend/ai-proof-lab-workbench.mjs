import { bridges } from "./ai-proof-lab-models.mjs";
import { analyzeGraph, confinementSweep, exploreSchedules, extendedFusion } from "./ai-proof-lab-workbench-models.mjs";

const get = id => document.getElementById(id);
const lands = ["A", "B", "C", "D"];

export function activeBridges() {
    const ids = new Set(Array.from(get("bridge-edges").querySelectorAll("input:checked"), input => Number(input.value)));
    return bridges.filter(edge => ids.has(edge.id));
}

function renderGraph() {
    const graph = analyzeGraph(activeBridges());
    const odd = graph.odd.map(index => lands[index]).join(", ") || "none";
    const components = graph.components.length;
    const verdict = graph.eulerian ? "An Euler trail exists." : "No Euler trail.";
    get("graph-result").textContent = `${verdict} Odd-degree vertices: ${odd}. Components with edges: ${components}.`;
    get("graph-complexity").textContent = `Mask 0b${graph.bits}. Exact search memoized ${graph.states} nonterminal states. The empty graph admits the empty trail from each vertex.`;
    get("graph-counters").replaceChildren(...lands.map((land, index) => {
        const row = document.createElement("tr");
        [land, graph.degrees[index], graph.routes[index]].forEach((text, column) => {
            const cell = document.createElement(column === 0 ? "th" : "td");
            if (column === 0) cell.scope = "row";
            cell.textContent = text;
            row.append(cell);
        });
        return row;
    }));
}

get("bridge-edges").addEventListener("change", renderGraph);
renderGraph();

export function bookingRequests(withThird = false) {
    const start = Number(get("booking-time").value);
    const requests = [
        { name: "A", room: 1, start: 540, finish: 600 },
        { name: "B", room: Number(get("booking-room").value), start, finish: start + 60 },
    ];
    if (withThird) requests.push({ name: "C", room: 1, start: 600, finish: 660 });
    return requests;
}

let executions;
function renderExecution() {
    const execution = executions[Number(get("schedule-case").value)];
    const lines = execution.trace.map(({ request, text, version }) => `${request} · ${text} · store version ${version}`);
    const booked = execution.booked.map(request => request.name).join(", ") || "none";
    lines.push(`Confirmed: ${booked}. Invariant ${execution.overlap ? "violated" : "preserved"}.`);
    get("schedule-trace").replaceChildren(...lines.map(text => {
        const item = document.createElement("li");
        item.textContent = text;
        return item;
    }));
}

function renderSchedules() {
    executions = exploreSchedules(bookingRequests(get("schedule-third").checked), get("schedule-protocol").value);
    const unsafe = executions.filter(execution => execution.overlap).length;
    get("schedule-summary").textContent = `${executions.length} complete schedules. ${unsafe} violate the no-overlap invariant.`;
    const select = get("schedule-case");
    select.replaceChildren(...executions.map((execution, index) => new Option(
        `Execution ${index + 1} · ${execution.overlap ? "overlap" : "safe"}`, index,
    )));
    const counterexample = executions.findIndex(execution => execution.overlap);
    const retry = executions.findIndex(execution => execution.trace.some(action => action.text.includes("retry")));
    select.value = String(Math.max(counterexample, retry, 0));
    renderExecution();
}

for (const id of ["booking-time", "booking-room", "schedule-third", "schedule-protocol"]) {
    get(id).addEventListener("change", renderSchedules);
}
get("schedule-case").addEventListener("change", renderExecution);
renderSchedules();

export const sweepFields = ["sweep-conversion", "sweep-heater", "sweep-fixed", "sweep-radiation"].map(get);
const boundsChecked = input => {
    const value = input.valueAsNumber;
    const entered = Number.isFinite(value) ? value : Number(input.defaultValue);
    return Math.max(Number(input.min), Math.min(Number(input.max), entered));
};

export function readPlant() {
    const [conversion, heaterEfficiency, fixedLoad, radiation] = sweepFields.map(boundsChecked);
    return { conversion: conversion / 100, heaterEfficiency: heaterEfficiency / 100, fixedLoad, recovery: 0.9, radiation };
}

function drawSweep(samples, currentTime) {
    const canvas = get("sweep-chart");
    const width = canvas.clientWidth || 300;
    const height = width < 500 ? 220 : 290;
    const scaleFactor = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * scaleFactor);
    canvas.height = Math.round(height * scaleFactor);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(scaleFactor, 0, 0, scaleFactor, 0, 0);
    const left = 49;
    const right = width - 17;
    const top = 23;
    const bottom = height - 35;
    const minimum = Math.min(0, ...samples.flatMap(sample => [sample.net, sample.deficit]));
    const maximum = Math.max(1, ...samples.flatMap(sample => [sample.net, sample.external, sample.deficit]));
    const scale = 10 ** Math.floor(Math.log10((maximum - minimum) / 4));
    const tick = Math.ceil((maximum - minimum) / (4 * scale)) * scale;
    const lower = Math.floor(minimum / tick) * tick;
    const upper = Math.ceil(maximum / tick) * tick;
    const mapX = time => left + (time - 1) * (right - left) / 4;
    const mapY = value => bottom - (value - lower) * (bottom - top) / (upper - lower);
    const styles = getComputedStyle(canvas);
    const ink = styles.getPropertyValue("--text-secondary").trim();
    ctx.font = width < 500 ? "11px system-ui" : "13px system-ui";
    ctx.fillStyle = ink;
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    for (let value = lower; value <= upper; value += tick) {
        ctx.globalAlpha = value === 0 ? 0.9 : 0.25;
        ctx.strokeStyle = ink;
        ctx.beginPath();
        ctx.moveTo(left, mapY(value));
        ctx.lineTo(right, mapY(value));
        ctx.stroke();
        ctx.globalAlpha = 1;
        ctx.fillText(String(Math.round(value)), left - 8, mapY(value));
    }
    ctx.textAlign = "center";
    ctx.fillText("MW", 16, 8);
    for (let time = 1; time <= 5; time++) ctx.fillText(`${time} s`, mapX(time), bottom + 17);
    ctx.strokeStyle = ink;
    ctx.setLineDash([3, 5]);
    ctx.beginPath();
    ctx.moveTo(mapX(currentTime), top);
    ctx.lineTo(mapX(currentTime), bottom);
    ctx.stroke();
    ctx.setLineDash([]);
    for (const [field, customProperty, dash] of [
        ["net", "--sweep-net", []],
        ["external", "--sweep-heating", [8, 5]],
        ["deficit", "--sweep-deficit", [2, 5]],
    ]) {
        ctx.strokeStyle = styles.getPropertyValue(customProperty).trim();
        ctx.setLineDash(dash);
        ctx.lineWidth = 2;
        ctx.beginPath();
        samples.forEach((sample, index) => {
            const point = [mapX(sample.time), mapY(sample[field])];
            if (index === 0) ctx.moveTo(...point);
            else ctx.lineTo(...point);
        });
        ctx.stroke();
    }
    ctx.setLineDash([]);
    ctx.lineWidth = 1;
}

export function renderSweep(inputs, plant) {
    const sweep = confinementSweep(inputs, plant);
    const describe = point => point ? `${point.boundary ? "by " : "at "}${point.time.toFixed(2)} s` : "outside the 1–5 s sweep";
    get("sweep-status").textContent = `Electrical breakeven ${describe(sweep.gridBreakeven)}. α-heating balance ${describe(sweep.alphaBalance)}.`;
    const point = extendedFusion(inputs, plant);
    get("sweep-current").textContent = `At τE = ${inputs.time.toFixed(1)} s: α-heating ${point.alpha.toFixed(1)} MW, transport loss ${point.transport.toFixed(1)} MW, radiative loss ${point.radiation.toFixed(1)} MW, and nTτE = ${point.triple.toFixed(1)} × 10²⁰ keV·s·m⁻³.`;
    drawSweep(sweep.samples, inputs.time);
}
