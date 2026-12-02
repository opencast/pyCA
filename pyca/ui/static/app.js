// pyCA web interface
//
// Loads the state of the capture agent from the JSON API and renders it. The
// data is reloaded every `refresh` seconds (URL parameter, default: 10).

// Icons from Font Awesome Free (https://fontawesome.com), CC BY 4.0 License
const ICONS = {
    'exclamation-triangle': 'M256 0c14.7 0 28.2 8.1 35.2 21l216 400c6.7 12.4 6.4 27.4-.8 39.5S486.1 480 472 480L40 480c-14.1 0-27.2-7.4-34.4-19.5s-7.5-27.1-.8-39.5l216-400c7-12.9 20.5-21 35.2-21zm0 352a32 32 0 1 0 0 64 32 32 0 1 0 0-64zm0-192c-18.2 0-32.7 15.5-31.4 33.7l7.4 104c.9 12.5 11.4 22.3 23.9 22.3 12.6 0 23-9.7 23.9-22.3l7.4-104c1.3-18.2-13.1-33.7-31.4-33.7z',
    'sync': 'M65.9 228.5c13.3-93 93.4-164.5 190.1-164.5 53 0 101 21.5 135.8 56.2 .2 .2 .4 .4 .6 .6l7.6 7.2-47.9 0c-17.7 0-32 14.3-32 32s14.3 32 32 32l128 0c17.7 0 32-14.3 32-32l0-128c0-17.7-14.3-32-32-32s-32 14.3-32 32l0 53.4-11.3-10.7C390.5 28.6 326.5 0 256 0 127 0 20.3 95.4 2.6 219.5 .1 237 12.2 253.2 29.7 255.7s33.7-9.7 36.2-27.1zm443.5 64c2.5-17.5-9.7-33.7-27.1-36.2s-33.7 9.7-36.2 27.1c-13.3 93-93.4 164.5-190.1 164.5-53 0-101-21.5-135.8-56.2-.2-.2-.4-.4-.6-.6l-7.6-7.2 47.9 0c17.7 0 32-14.3 32-32s-14.3-32-32-32L32 320c-8.5 0-16.7 3.4-22.7 9.5S-.1 343.7 0 352.3l1 127c.1 17.7 14.6 31.9 32.3 31.7S65.2 496.4 65 478.7l-.4-51.5 10.7 10.1c46.3 46.1 110.2 74.7 180.7 74.7 129 0 235.7-95.4 253.4-219.5z',
};

const ERROR_STATES = ['partial recording', 'failed recording'];
const RETRY_STATES = ['failed uploading', 'paused after recording'];

// Terminal color codes, e.g. in log lines of the development server
const ANSI_CODES = new RegExp(String.fromCharCode(27) + '\\[[0-9;]*m', 'g');

// Number of events to show and how many more to show on request
const state = {
    limit_upcoming: 5,
    limit_processed: 15,
    upcoming: [],
    recorded: [],
    // IDs of events with a pending retry request
    pending: new Set(),
};

// Create an element with attributes and children (elements or strings).
function el(tag, attributes = {}, ...children) {
    const element = document.createElement(tag);
    for (const [key, value] of Object.entries(attributes)) {
        element.setAttribute(key, value);
    }
    element.append(...children);
    return element;
}

function icon(name, spin = false) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('class', spin ? 'icon spin' : 'icon');
    svg.setAttribute('viewBox', '0 0 512 512');
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('fill', 'currentColor');
    path.setAttribute('d', ICONS[name]);
    svg.append(path);
    return svg;
}

// Format a number of bytes with a suitable unit.
function format_bytes(bytes) {
    if (bytes === 0) return '0 Bytes';

    const k = 1024;
    const sizes = ['Bytes', 'KB', 'MB', 'GB', 'TB', 'PB', 'EB', 'ZB', 'YB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));

    return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
}

function format_time(seconds) {
    return new Date(seconds * 1000).toLocaleString();
}

async function get(path) {
    const response = await fetch(path);
    if (!response.ok) {
        throw new Error(`Request to ${path} failed: ${response.status}`);
    }
    return response.json();
}

function update_name(response) {
    document.getElementById('name').textContent = response.meta.name;
}

function update_services(response) {
    const set = (id, busy, text) => {
        const element = document.getElementById(id);
        element.textContent = busy ? text : 'Idle';
        element.className = busy ? 'active' : 'inactive';
    };
    set('capture', response.meta.services.capture === 'busy', 'Recording');
    set('upload', response.meta.services.ingest === 'busy', 'Uploading');
}

function update_events(response) {
    state.recorded = response.data.filter(x => x.attributes.status !== 'upcoming');
    // An event being recorded is still listed as upcoming event as well
    const in_processing = state.recorded.length ? state.recorded[0].id : null;
    state.upcoming = response.data
        .filter(x => x.attributes.status === 'upcoming')
        .filter(x => x.id !== in_processing);
    document.getElementById('upcoming').textContent = state.upcoming.length;
    document.getElementById('processed').textContent = state.recorded.length;
    render_events();
}

function more_row(text, on_click) {
    const button = el('button', { type: 'button' }, text);
    button.addEventListener('click', on_click);
    return el('tr', { class: 'extendlist' },
        el('td', { colspan: 4, class: 'more' }, button));
}

function event_row(event) {
    const pending = state.pending.has(event.id);
    const status = pending ? 'action pending' : event.attributes.status;
    const status_cell = el('div', { class: 'event_status' }, status);
    if (ERROR_STATES.includes(status)) {
        status_cell.append(el('span', { class: 'warning' },
            icon('exclamation-triangle')));
    }
    if (pending || RETRY_STATES.includes(status)) {
        const button = el('button', {
            type: 'button',
            class: 'action',
            title: 'Retry upload',
        }, icon('sync', pending));
        button.addEventListener('click', () => retry_ingest(event));
        status_cell.append(button);
    }
    const title = event.attributes.title;
    return el('tr', {},
        el('td', { class: 'title', title: title }, title),
        el('td', {}, format_time(event.attributes.start)),
        el('td', {}, format_time(event.attributes.end)),
        el('td', {}, status_cell));
}

function render_events() {
    const rows = [];
    if (state.upcoming.length > state.limit_upcoming) {
        rows.push(more_row('more upcoming events…', () => {
            state.limit_upcoming += 5;
            render_events();
        }));
    }
    rows.push(...state.upcoming.slice(0, state.limit_upcoming).map(event_row));
    rows.push(...state.recorded.slice(0, state.limit_processed).map(event_row));
    if (state.recorded.length > state.limit_processed) {
        rows.push(more_row('more recorded events…', () => {
            state.limit_processed += 5;
            render_events();
        }));
    }
    document.getElementById('events').replaceChildren(...rows);
}

async function retry_ingest(event) {
    if (state.pending.has(event.id)) {
        return;
    }
    state.pending.add(event.id);
    render_events();
    try {
        const response = await fetch('/api/events/' + event.id, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/vnd.api+json' },
            body: JSON.stringify({
                data: [{
                    attributes: { status: 'finished recording' },
                    id: event.id,
                    type: 'event',
                }]
            }),
        });
        if (!response.ok) {
            throw new Error(`Retry failed: ${response.status}`);
        }
        event.attributes.status = 'finished recording';
    } catch (error) {
        console.error(error);
    } finally {
        state.pending.delete(event.id);
        render_events();
    }
}

function update_previews(response) {
    const container = document.getElementById('preview-images');
    const images = response.data.map(x => {
        const src = `/img/${x.attributes.id}?${Date.now()}`;
        return el('img', { src: src, alt: `Preview image ${x.id}` });
    });
    container.replaceChildren(...images);
    document.getElementById('no-preview').hidden = images.length > 0;
}

function metric_group(header, metrics) {
    return el('tbody', {},
        el('tr', {}, el('th', { colspan: 2 }, header)),
        ...metrics.map(([name, value]) =>
            el('tr', {}, el('td', {}, name), el('td', {}, value))));
}

function update_metrics(response) {
    const meta = response.meta;
    const groups = [];

    const machine = [];
    if (meta.load) {
        const load = meta.load;
        machine.push(['Load Averages', `${load['1m']} ${load['5m']} ${load['15m']}`]);
    }
    const disk = meta.disk_usage_in_bytes;
    if (disk) {
        const used = (disk.used / disk.total) * 100;
        machine.push(['Disk Usage',
            `${used.toFixed(0)}% (${format_bytes(disk.free)} free)`]);
    }
    const memory = meta.memory_usage_in_bytes;
    if (memory) {
        const used = (memory.used / memory.total) * 100;
        let value = `${used.toFixed(0)}% (${format_bytes(memory.free)} free`;
        // Buffers and cache are not available on all systems
        if (memory.buffers !== null || memory.cached !== null) {
            const cached = (memory.buffers || 0) + (memory.cached || 0);
            value += `, ${format_bytes(cached)} buffers/cached`;
        }
        machine.push(['Memory Usage', value + ')']);
    }
    if (machine.length) {
        groups.push(metric_group('Machine', machine));
    }

    if (meta.services.length) {
        groups.push(metric_group('Services', meta.services.map(service => [
            service.name[0].toUpperCase() + service.name.slice(1),
            service.status,
        ])));
    }

    // The time of the last update is in UTC but without time zone
    let last_synchronized = meta.upstream.last_synchronized;
    if (last_synchronized) {
        if (!/(Z|[+-]\d\d:?\d\d)$/.test(last_synchronized)) {
            last_synchronized += 'Z';
        }
        last_synchronized = new Date(last_synchronized).toLocaleString();
    }
    groups.push(metric_group('Upstream',
        [['Last Schedule Update', last_synchronized || 'never']]));

    document.getElementById('metrics').replaceChildren(...groups);
}

async function update_logs() {
    const response = await fetch('/api/logs');
    // Logs are disabled if there is no log command
    if (response.status === 404) {
        document.getElementById('logs').hidden = true;
        return;
    }
    if (!response.ok) {
        throw new Error(`Request to /api/logs failed: ${response.status}`);
    }
    const lines = (await response.json()).data[0].attributes.lines;
    const section = document.getElementById('logs');
    section.querySelector('pre').textContent = lines
        .map(line => line.replace(ANSI_CODES, ''))
        .join('\n');
    section.hidden = lines.length === 0;
}

// Load all data from the backend and update the page.
function update() {
    const updates = [
        get('/api/name').then(update_name),
        get('/api/services').then(update_services),
        get('/api/events').then(update_events),
        get('/api/previews').then(update_previews),
        get('/api/metrics').then(update_metrics),
        update_logs(),
    ];
    return Promise.allSettled(updates).then(results => {
        results
            .filter(result => result.status === 'rejected')
            .forEach(result => console.error(result.reason));
    });
}

async function schedule(event) {
    event.preventDefault();
    const form = event.target;
    const scheduling = document.getElementById('scheduling');
    form.hidden = true;
    scheduling.hidden = false;
    try {
        const response = await fetch('/api/schedule', {
            method: 'POST',
            headers: { 'Content-Type': 'application/vnd.api+json' },
            body: JSON.stringify({
                data: [{
                    title: form.elements.title.value,
                    creator: form.elements.creator.value,
                    duration: Math.round(form.elements.duration.valueAsNumber * 60),
                }]
            }),
        });
        if (response.status === 409) {
            alert('Conflict: A scheduled recording exists during this time.');
        } else if (!response.ok) {
            throw new Error(`Scheduling failed: ${response.status}`);
        }
    } catch (error) {
        console.error(error);
    } finally {
        form.hidden = false;
        scheduling.hidden = true;
    }
}

document.getElementById('schedule').addEventListener('submit', schedule);

// Reload the data periodically. Wait for one update to finish before
// scheduling the next one so that slow requests do not pile up.
const refresh = new URLSearchParams(window.location.search).get('refresh') || 10;
(async function loop() {
    await update();
    setTimeout(loop, refresh * 1000);
})();
