const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

class Element {
    handlers = {};
    dataset = {};
    nodes = {};
    addEventListener(name, fn) { this.handlers[name] = fn; }
    dispatchEvent(event) { return this.handlers[event.type](event); }
    querySelector(selector) { return this.nodes[selector] ??= new Element(); }
    getAttribute(name) { return this[name]; }
    focus() {}
    showModal() { this.visible = true; }
    close() { this.visible = false; }
}

function setup({page = 'https://example.test/moderation/leaks/', storage = new Map(), count = 3, process} = {}) {
    const doc = new Element();
    const get = id => doc.querySelector('#' + id);
    const bar = get('review-bar');
    const form = get('campaign-run');
    const dialog = get('review-confirm');
    form.closest = () => dialog;
    form.dataset.next = '?after=90:10';
    get('campaign-meter').dataset.batchSize = '100';
    const boxes = Array.from({length: count}, (_, i) => ({
        value: i + 1, checked: true, dataset: {posts: 10, pages: 0, images: 0, comments: 0},
    }));
    doc.getElementById = get;
    doc.querySelectorAll = () => boxes;
    const actions = [];
    let next, timer;
    let now = 0;
    const context = vm.createContext({
        document: doc, window: new Element(), Event, URLSearchParams, URL,
        performance: {now: () => now},
        setInterval(fn, ms) {
            assert.equal(ms, 1000);
            assert.equal(timer, undefined);
            timer = fn;
            return 1;
        },
        clearInterval(id) { assert.equal(id, 1); timer = undefined; },
        sessionStorage: {
            setItem: (key, value) => storage.set(key, value),
            getItem: key => storage.get(key) ?? null,
            removeItem: key => storage.delete(key),
        },
        FormData: class extends Map { constructor() { super(); } },
        location: {href: page, assign: url => { next = new URL(url, page).href; }},
        fetch: async (url, {body}) => {
            const action = body.get('action') || 'prepare';
            actions.push(action);
            const blogs = boxes.filter(box => box.checked).length;
            if (action === 'prepare') {
                assert.equal(body.get('ids'), boxes.filter(box => box.checked).map(box => box.value).join(','));
                return {ok: true, json: async () => ({
                    action: '/action/', detail: '/detail/',
                    totals: {blogs, posts: blogs * 10, pages: 0, images: 0, comments: 0, excluded_changed: 0},
                })};
            }
            if (action === 'process' && process) return {ok: true, json: process};
            const deleted = action === 'process' ? blogs : 0;
            return {ok: true, json: async () => ({
                deleted, skipped: 0, remaining: blogs - deleted, finished: deleted === blogs, cancelled: action === 'cancel',
            })};
        },
    });
    for (const name of ['review', 'campaign']) {
        const template = path.join(__dirname, '../../templates/partials/moderation_' + name + '_script.html');
        vm.runInContext(fs.readFileSync(template, 'utf8').match(/<script>([\s\S]*?)<\/script>/)[1], context);
    }
    return {
        get, bar, form, dialog, boxes, actions, storage,
        get next() { return next; },
        get ticking() { return Boolean(timer); },
        advance(seconds) { now += seconds * 1000; timer?.(); },
    };
}

test('select all and none update the page selection and totals without submitting', () => {
    const {get, bar, boxes, actions} = setup();
    const all = get('review-all');
    bar.querySelector('[value=none]').dispatchEvent(new Event('click'));
    assert.equal(all.checked, false);
    assert.equal(bar.querySelector('[type=submit]').disabled, true);
    assert.ok(boxes.every(box => !box.checked));
    bar.querySelector('[value=all]').dispatchEvent(new Event('click'));
    assert.equal(all.checked, true);
    assert.ok(boxes.every(box => box.checked));
    assert.equal(get('review-count').textContent, '3 of 3 eligible selected · 30 posts');
    assert.equal(bar.querySelector('[type=submit]').disabled, false);
    all.checked = false;
    all.dispatchEvent(new Event('change'));
    assert.ok(boxes.every(box => !box.checked));
    assert.deepEqual(actions, []);
});

test('reviewing a page excludes unchecked rows, allows cancellation and advances only after confirmation', async () => {
    const ui = setup();
    const {get, bar, form, dialog, boxes, actions} = ui;
    const submit = new Event('submit');
    boxes[1].checked = false;
    await bar.dispatchEvent(submit);
    assert.equal(dialog.visible, true);
    assert.equal(get('review-impact').textContent, '20 posts · 1 unchecked');
    assert.equal(get('campaign-meter').hidden, true);
    assert.equal(get('review-question').textContent, 'Permanently delete 2 blogs?');
    assert.deepEqual(actions, ['prepare']);
    await get('campaign-cancel').dispatchEvent(new Event('click'));
    assert.equal(dialog.visible, false);
    assert.equal(ui.next, undefined);
    await bar.dispatchEvent(submit);
    await form.dispatchEvent(submit);
    assert.deepEqual(actions, ['prepare', 'cancel', 'prepare', 'confirm', 'process']);
    assert.equal(ui.next, 'https://example.test/moderation/leaks/?after=90:10');
    const next = setup({page: ui.next, storage: ui.storage});
    assert.equal(next.get('review-result').textContent, 'Deletion complete. 2 deleted · 0 skipped.');
    assert.equal(ui.storage.size, 0);
    assert.equal(ui.ticking, false);
});

test('progress includes skips, measures active time and pauses between batches without polling', async () => {
    let respond;
    const ui = setup({count: 250, process: () => new Promise(resolve => { respond = resolve; })});
    const {get, bar, form, actions} = ui;
    const submit = new Event('submit');
    const confirm = form.querySelector('button[type="submit"]');
    const pause = get('campaign-pause');
    const cancel = get('campaign-cancel');
    const timing = get('campaign-timing');
    await bar.dispatchEvent(submit);
    assert.equal(get('review-impact').textContent, '2,500 posts');
    const run = form.dispatchEvent(submit);
    await new Promise(setImmediate);
    assert.equal(get('review-question').textContent, 'Deleting 250 blogs…');
    assert.equal(get('campaign-summary').hidden, true);
    assert.equal(get('review-link').hidden, true);
    assert.equal(confirm.hidden, true);
    assert.equal(cancel.hidden, true);
    assert.equal(pause.hidden, false);
    ui.advance(10);
    assert.equal(timing.textContent, 'Batch 1 of 3 · 10s elapsed');
    assert.deepEqual(actions, ['prepare', 'confirm', 'process']);
    respond({deleted: 97, skipped: 3, remaining: 150, last: {username: 'another-blog'}});
    await new Promise(setImmediate);
    assert.equal(get('campaign-percent').textContent, '40%');
    assert.equal(get('campaign-completed').value, 100);
    assert.equal(get('campaign-progress').textContent, '97 deleted · 3 skipped · 150 remaining');
    assert.equal(timing.textContent, 'Batch 2 of 3 · 10s elapsed · About 15s left');
    ui.advance(5);
    assert.match(timing.textContent, /About 10s left/);
    await pause.dispatchEvent(new Event('click'));
    assert.equal(pause.disabled, true);
    respond({deleted: 197, skipped: 3, remaining: 50});
    await run;
    assert.equal(ui.ticking, false);
    assert.equal(get('review-question').textContent, 'Deletion paused');
    assert.equal(get('campaign-percent').textContent, '80%');
    assert.equal(confirm.textContent, 'Resume deletion');
    assert.equal(cancel.textContent, 'Cancel remaining');
    assert.equal(cancel.hidden, false);
    assert.equal(pause.hidden, true);
    ui.advance(60);
    const resume = form.dispatchEvent(submit);
    await new Promise(setImmediate);
    assert.match(timing.textContent, /Batch 3 of 3 · 15s elapsed/);
    respond({deleted: 246, skipped: 4, remaining: 0, finished: true});
    await resume;
    assert.equal(ui.ticking, false);
    assert.deepEqual(actions, ['prepare', 'confirm', 'process', 'process', 'process']);
    assert.equal(get('campaign-percent').textContent, '100%');
    const next = setup({page: ui.next, storage: ui.storage});
    assert.match(next.get('review-result').textContent, /246 deleted · 4 skipped/);
});

test('a failed request stops the clock, keeps the saved link and never auto-retries', async () => {
    const ui = setup({process: async () => { throw Error('Lost connection'); }});
    await ui.bar.dispatchEvent(new Event('submit'));
    await ui.form.dispatchEvent(new Event('submit'));
    ui.advance(60);
    assert.deepEqual(ui.actions, ['prepare', 'confirm', 'process']);
    assert.equal(ui.ticking, false);
    assert.equal(ui.next, undefined);
    assert.equal(ui.get('review-link').hidden, false);
    assert.equal(ui.get('review-question').textContent, 'Processing stopped');
    assert.match(ui.get('campaign-message').textContent, /Lost connection/);
});

test('cancelling a paused selection goes to its saved result and never advances the queue', async () => {
    let respond;
    const ui = setup({count: 150, process: () => new Promise(resolve => { respond = resolve; })});
    await ui.bar.dispatchEvent(new Event('submit'));
    const run = ui.form.dispatchEvent(new Event('submit'));
    await new Promise(setImmediate);
    await ui.get('campaign-pause').dispatchEvent(new Event('click'));
    respond({deleted: 100, skipped: 0, remaining: 50});
    await run;
    await ui.get('campaign-cancel').dispatchEvent(new Event('click'));
    assert.deepEqual(ui.actions, ['prepare', 'confirm', 'process', 'cancel']);
    assert.equal(ui.next, 'https://example.test/detail/');
    assert.equal(ui.storage.size, 0);
    assert.equal(ui.ticking, false);
});
