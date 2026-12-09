import { bridges, cross, findRoute, fusionDefaults, simulateBooking } from "./ai-proof-lab-models.mjs";
import { analyzeGraph, extendedFusion } from "./ai-proof-lab-workbench-models.mjs";
import { activeBridges, bookingRequests, readPlant, renderSweep, sweepFields } from "./ai-proof-lab-workbench.mjs";

const get = id => document.getElementById(id);
const landNames = ["A", "B", "C", "D"];
const positions = [[137, 216], [352, 75], [352, 357], [572, 216]];
const start = get("bridge-start");
const choices = get("bridge-choices");
const hint = get("bridge-hint");
let land = Number(start.value);
let crossed = [];

function drawMap() {
    const canvas = get("bridge-map");
    const ctx = canvas.getContext("2d");
    const colors = getComputedStyle(document.documentElement);
    const accent = colors.getPropertyValue("--accent-blue").trim();
    const text = colors.getPropertyValue("--text-primary").trim();
    const background = colors.getPropertyValue("--bg-dark").trim();

    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    const active = activeBridges();
    for (const bridge of bridges) {
        const [x, y] = positions[bridge.left];
        const [endX, endY] = positions[bridge.right];
        const midX = (x + endX) / 2;
        const midY = (y + endY) / 2 + bridge.bend;
        const used = crossed.includes(bridge.id);
        const removed = !active.includes(bridge);
        ctx.globalAlpha = removed ? 0.28 : used ? 0.64 : 1;
        ctx.strokeStyle = accent;
        ctx.lineWidth = 5;
        ctx.setLineDash(removed || used ? [10, 8] : []);
        ctx.beginPath();
        ctx.moveTo(x, y);
        ctx.quadraticCurveTo(midX, midY + bridge.bend, endX, endY);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = background;
        ctx.beginPath();
        ctx.arc(midX, midY, 16, 0, 2 * Math.PI);
        ctx.fill();
        ctx.fillStyle = text;
        ctx.font = "bold 21px system-ui";
        ctx.fillText(bridge.id, midX, midY + 1);
    }
    ctx.globalAlpha = 1;
    positions.forEach(([x, y], index) => {
        ctx.beginPath();
        ctx.arc(x, y, 30, 0, 2 * Math.PI);
        ctx.fillStyle = index === land ? accent : background;
        ctx.fill();
        ctx.strokeStyle = accent;
        ctx.lineWidth = 3;
        ctx.stroke();
        ctx.fillStyle = index === land ? background : text;
        ctx.font = "bold 28px system-ui";
        ctx.fillText(landNames[index], x, y + 1);
    });
}

function renderRoute(followFocus = false) {
    const active = activeBridges();
    const available = active.filter(bridge => !crossed.includes(bridge.id) && cross(bridge, land) !== null);
    const count = `${crossed.length} of ${active.length} bridges crossed.`;
    const state = crossed.length === active.length
        ? "You crossed every bridge exactly once."
        : available.length ? `You are on ${landNames[land]}.` : "No unused bridge leaves this land.";
    get("bridge-status").textContent = `${state} ${count}`;
    choices.replaceChildren(...available.map(bridge => {
        const button = document.createElement("button");
        button.type = "button";
        button.dataset.bridge = bridge.id;
        button.textContent = `Bridge ${bridge.id} to ${landNames[cross(bridge, land)]}`;
        return button;
    }));
    hint.hidden = true;
    drawMap();
    if (followFocus) (choices.firstElementChild || get("bridge-reset")).focus();
}

function resetRoute() {
    land = Number(start.value);
    crossed = [];
    renderRoute();
}

choices.addEventListener("click", event => {
    const id = Number(event.target.dataset.bridge);
    const bridge = activeBridges().find(edge => edge.id === id);
    if (!bridge) return;
    crossed.push(id);
    land = cross(bridge, land);
    renderRoute(true);
});
start.addEventListener("change", resetRoute);
get("bridge-edges").addEventListener("change", resetRoute);
get("bridge-reset").addEventListener("click", resetRoute);
get("bridge-explain").addEventListener("click", () => {
    const active = activeBridges();
    const graph = analyzeGraph(active);
    const remaining = active.filter(bridge => !crossed.includes(bridge.id));
    const tail = findRoute(land, remaining);
    const viableStart = graph.routes.findIndex(count => count > 0);
    if (tail) hint.textContent = tail.length ? `From here you can finish via bridges ${tail.join(" → ")}.` : "The route is complete.";
    else if (viableStart >= 0) {
        const example = findRoute(viableStart, active);
        hint.textContent = `There is no continuation from this state. Reset and start at ${landNames[viableStart]}. One complete route is ${example.join(" → ")}.`;
    } else if (graph.components.length > 1) hint.textContent = "There are edges in disconnected components. A single trail cannot reach both.";
    else hint.textContent = "Four vertices have odd degree. A complete trail can leave an unpaired edge only at its start and finish.";
    hint.hidden = false;
});
renderRoute();

function renderBooking(atomic) {
    const requests = bookingRequests();
    const result = simulateBooking(requests, atomic);
    get("booking-status").textContent = result.overlap
        ? "Double booking. Both requests confirmed an overlapping time in Room 1."
        : result.booked.length === requests.length ? "Both requests confirmed without an overlap." : "Only request A confirmed. Request B saw the conflict.";
    get("booking-trace").replaceChildren(...result.trace.map(line => {
        const row = document.createElement("li");
        row.textContent = line;
        return row;
    }));
}

get("booking-naive").addEventListener("click", () => renderBooking(false));
get("booking-atomic").addEventListener("click", () => renderBooking(true));
for (const id of ["booking-time", "booking-room"]) {
    get(id).addEventListener("change", () => {
        get("booking-status").textContent = "Run a reservation method with the new request.";
        get("booking-trace").replaceChildren();
    });
}

const fusionInputs = Object.fromEntries(Object.keys(fusionDefaults).map(name => [name, get(`fusion-${name}`)]));
const mw = value => `${value.toFixed(1)} MW`;

function drawReactor(temp, density) {
    const canvas = get("fusion-reactor");
    const ctx = canvas.getContext("2d");
    const colors = getComputedStyle(document.documentElement);
    const vessel = colors.getPropertyValue("--text-secondary").trim();
    const coils = colors.getPropertyValue("--accent-blue").trim();
    const plasmaColor = `hsl(${235 + (temp - 10) * 11} 88% 57%)`;
    const centerX = canvas.width / 2;
    const centerY = canvas.height / 2;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.save();
    ctx.translate(centerX, centerY);

    for (const [offset, width, height, line, stroke] of [
        [12, 207, 70, 26, vessel],
        [0, 208, 71, 28, coils],
        [-3, 205, 66, 22, vessel],
    ]) {
        ctx.strokeStyle = stroke;
        ctx.globalAlpha = 0.25;
        ctx.lineWidth = line;
        ctx.beginPath();
        ctx.ellipse(0, offset, width, height, 0, 0, Math.PI * 2);
        ctx.stroke();
    }

    ctx.globalAlpha = 0.9;
    ctx.strokeStyle = plasmaColor;
    ctx.shadowColor = plasmaColor;
    ctx.shadowBlur = 12 + 11 * density;
    ctx.lineWidth = 4 + 4 * density;
    ctx.beginPath();
    ctx.ellipse(0, -3, 203, 65, 0, 0, Math.PI * 2);
    ctx.stroke();
    ctx.shadowBlur = 0;
    ctx.strokeStyle = coils;
    ctx.globalAlpha = 0.35;
    ctx.lineWidth = 4;
    for (let angle = 0; angle < 2 * Math.PI; angle += Math.PI / 6) {
        const x = Math.cos(angle);
        const y = Math.sin(angle);
        ctx.beginPath();
        ctx.moveTo(x * 181, y * 52);
        ctx.quadraticCurveTo(x * 212, y * 76 - 12, x * 232, y * 82);
        ctx.stroke();
    }
    ctx.restore();
}

function renderFusion() {
    const inputs = Object.fromEntries(Object.entries(fusionInputs).map(([name, input]) => [name, Number(input.value)]));
    const plant = readPlant();
    const result = extendedFusion(inputs, plant);
    const output = {
        "temp-value": `${inputs.temp} keV`,
        "density-value": `${inputs.density.toFixed(2)} × 10²⁰ m⁻³`,
        "time-value": `${inputs.time.toFixed(1)} s`,
        power: mw(result.power),
        heating: mw(result.heating),
        gain: result.gain === null ? "Self-heating in model" : result.gain.toFixed(2),
        electric: mw(result.electric),
        consumed: mw(result.consumed),
        net: mw(result.net),
    };
    for (const [name, value] of Object.entries(output)) get(`fusion-${name}`).textContent = value;
    const direction = result.net >= 0 ? "Exports to the grid" : "Draws from the grid";
    get("fusion-status").textContent = `${direction} · ${mw(Math.abs(result.net))}`;
    get("fusion-compare").disabled = Number(fusionInputs.time.value) >= Number(fusionInputs.time.max);
    drawReactor(inputs.temp, inputs.density);
    renderSweep(inputs, plant);
    return result;
}

for (const input of [...Object.values(fusionInputs), ...sweepFields]) {
    input.addEventListener("input", () => {
        get("fusion-explanation").textContent = "";
        renderFusion();
    });
}
get("fusion-reset").addEventListener("click", () => {
    for (const [name, value] of Object.entries(fusionDefaults)) fusionInputs[name].value = value;
    for (const field of sweepFields) field.value = field.defaultValue;
    get("fusion-explanation").textContent = "";
    renderFusion();
});
get("fusion-compare").addEventListener("click", () => {
    const before = renderFusion();
    const oldTime = Number(fusionInputs.time.value);
    const nextTime = Math.min(Number(fusionInputs.time.max), oldTime + 0.5);
    fusionInputs.time.value = nextTime.toFixed(1);
    const after = renderFusion();
    const reduction = before.heating - after.heating;
    const change = reduction > 0 ? `external plasma heating fell by ${mw(reduction)}`
        : "external plasma heating stayed at zero";
    get("fusion-explanation").textContent = `From ${oldTime.toFixed(1)} to ${nextTime.toFixed(1)} s, ${change}. Grid balance went from ${mw(before.net)} to ${mw(after.net)}.`;
});
renderFusion();
new MutationObserver(() => {
    drawMap();
    renderFusion();
}).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
window.addEventListener("resize", renderFusion);

const verdicts = {
    booking: "Lean verified both safety claims for atomic reservation and optimistic version checks.",
    sqrt: "Lean accepted the full proof. Both a and b would have to be even, contradicting lowest terms.",
};

const tacticNotes = {
    direct: "The hypothesis relates two products. Its type does not match the divisibility goal.",
    arithmetic: "omega handles linear integer arithmetic. The square terms are nonlinear, so it cannot infer the parity lemma here.",
    apply: "apply reduces the divisibility goal to an equality with an unknown factor. exact squared instantiates that factor with b * b.",
    parity: "The explicit application supplies the factor b * b and the equality proof directly.",
    trace: "Lean printed the goals during elaboration and reported the final theorem’s axiom dependencies.",
};

function renderAttempts(list, attempts = []) {
    list.hidden = !attempts.length;
    list.replaceChildren(...attempts.map(attempt => {
        const li = document.createElement("li");
        const detail = document.createElement("details");
        const title = document.createElement("summary");
        title.textContent = `${attempt.accepted ? "Accepted" : "Rejected"} · ${attempt.tactic.replace("\n    ", " · ")}`;
        const diagnostic = document.createElement("pre");
        diagnostic.textContent = attempt.diagnostic || tacticNotes[attempt.step];
        detail.append(title, diagnostic);
        li.append(detail);
        return li;
    }));
}

async function runCheck(challenge, step, controls) {
    const panel = document.querySelector(`[data-proof-result="${challenge}"]`);
    const agentButton = controls.find(control => control.dataset.step === "agent");
    const template = get("proof-result-template");
    const result = panel.firstElementChild || panel.appendChild(template.content.firstElementChild.cloneNode(true));
    const status = result.querySelector("[role=status]");
    const explanation = result.querySelector(".proof-hint");
    const diagnostic = result.querySelector(".proof-diagnostic");
    const attempts = result.querySelector(".proof-attempts");
    const details = result.querySelector(".proof-details");
    let canRepair = agentButton && !agentButton.disabled;
    controls.forEach(control => { control.disabled = true; });
    result.setAttribute("aria-busy", "true");
    status.textContent = step === "agent" ? "Requesting a proposal for Lean…" : "Checking with Lean…";
    for (const item of [explanation, diagnostic, details, attempts]) item.hidden = true;
    const payload = { challenge, step };
    if (step === "configuration") {
        const graph = analyzeGraph(activeBridges());
        payload.mask = parseInt(graph.bits, 2);
        const claim = get("graph-claim").value;
        payload.expected = claim === "auto" ? graph.eulerian : claim === "exists";
    }
    try {
        const response = await fetch("/api/proof-lab/check", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
        });
        const data = await response.json();
        if (!response.ok) {
            status.textContent = data.error || "The Lean checker is unavailable. Try again in a moment.";
            return;
        }
        if (step === "direct" && !data.accepted) canRepair = true;
        if (step === "configuration") {
            const binary = payload.mask.toString(2).padStart(7, "0");
            const claim = payload.expected ? "an Euler trail exists" : "no Euler trail exists";
            status.textContent = data.accepted ? `Lean verified that ${claim} for mask 0b${binary}.`
                : `Lean rejected the trail prediction for mask 0b${binary}.`;
        } else {
            status.textContent = data.accepted ? verdicts[challenge] : "Lean rejected this step.";
        }
        if (challenge === "sqrt") {
            const reason = tacticNotes[data.step] || "";
            const origin = data.agent === "gemini" ? "Gemini proposed this step. "
                : data.agent === "guided" ? "The configured model was unavailable. Lean checked the curated repair. "
                    : step === "search" ? "Local tactic search explored these candidates in order. " : "";
            explanation.textContent = origin + reason;
            explanation.hidden = false;
        }
        renderAttempts(attempts, data.attempts);
        diagnostic.textContent = data.diagnostic;
        diagnostic.hidden = !data.diagnostic;
        details.querySelector("code").textContent = data.source;
        details.hidden = false;
    } catch {
        status.textContent = "The Lean checker is unavailable. Try again in a moment.";
    } finally {
        result.removeAttribute("aria-busy");
        controls.forEach(control => { control.disabled = control === agentButton && !canRepair; });
    }
}

document.querySelector(".proof-main").addEventListener("click", event => {
    const button = event.target.closest("button[data-check]");
    if (!button) return;
    const { check, step } = button.dataset;
    const controls = Array.from(document.querySelectorAll(`button[data-check="${check}"]`));
    runCheck(check, step, controls);
});
