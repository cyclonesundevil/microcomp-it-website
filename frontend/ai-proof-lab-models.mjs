export const bridges = [
    { id: 1, left: 0, right: 1, bend: -30 },
    { id: 2, left: 0, right: 1, bend: 30 },
    { id: 3, left: 0, right: 2, bend: -30 },
    { id: 4, left: 0, right: 2, bend: 30 },
    { id: 5, left: 0, right: 3, bend: 0 },
    { id: 6, left: 1, right: 3, bend: 0 },
    { id: 7, left: 2, right: 3, bend: 0 },
];

export function cross(bridge, land) {
    if (land === bridge.left) return bridge.right;
    if (land === bridge.right) return bridge.left;
    return null;
}

export function findRoute(land, remaining) {
    if (!remaining.length) return [];
    for (const bridge of remaining) {
        const next = cross(bridge, land);
        if (next === null) continue;
        const tail = findRoute(next, remaining.filter(edge => edge !== bridge));
        if (tail) return [bridge.id, ...tail];
    }
    return null;
}

export function compatible(a, b) {
    return a.room !== b.room || a.finish <= b.start || b.finish <= a.start;
}

export function simulateBooking(requests, atomic) {
    const booked = [];
    const trace = [];
    const check = request => {
        const available = booked.every(other => compatible(request, other));
        trace.push(`${request.name} checks availability and sees ${available ? "an open slot" : "a conflict"}.`);
        return available;
    };
    const commit = (request, available) => {
        if (available) booked.push(request);
        trace.push(`${request.name} ${available ? "confirms the appointment" : "declines the conflicting request"}.`);
    };
    if (atomic) {
        for (const request of requests) commit(request, check(request));
    } else {
        const availability = requests.map(check);
        requests.forEach((request, index) => commit(request, availability[index]));
    }
    return {
        booked,
        trace,
        overlap: booked.some((request, index) => booked.slice(index + 1).some(other => !compatible(request, other))),
    };
}

export const fusionDefaults = { temp: 15, density: 1, time: 3 };

export function fusionPlasma({ temp, density, time }) {
    // The rate approximation is only used over the lab's narrow temperature range.
    const normalizedTemp = temp / 15;
    const power = 500 * (density * normalizedTemp) ** 2;
    const loss = 200 * density * normalizedTemp * 3 / time;
    const alphaHeating = 0.2 * power;
    return { power, loss, alphaHeating };
}

export function fusionBalance(inputs) {
    const { power, loss, alphaHeating } = fusionPlasma(inputs);
    const heating = Math.max(0, loss - alphaHeating);
    const recoverableHeat = 0.9 * (power + heating);
    const electric = 0.35 * recoverableHeat;
    const consumed = 75 + heating / 0.45;
    return { power, heating, gain: heating > 0 ? power / heating : null, electric, consumed, net: electric - consumed };
}
