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
    showModal() { this.visible = true; }
    close() { this.visible = false; }
}

test('reviewing a page excludes unchecked rows, allows cancellation and advances only after confirmation', async () => {
    const doc = new Element();
    const get = id => doc.querySelector('#' + id);
    const bar = get('review-bar');
    const form = get('campaign-run');
    const dialog = get('review-confirm');
    form.closest = () => dialog;
    form.dataset.next = '?after=90:10';
    const boxes = [1, 2, 3].map(value => ({
        value, checked: true, dataset: {posts: 10, pages: 0, images: 0, comments: 0},
    }));
    doc.getElementById = get;
    doc.querySelectorAll = () => boxes;
    const actions = [];
    let next;
    const context = vm.createContext({
        document: doc, window: new Element(), Event, URLSearchParams,
        FormData: class extends Map { constructor() { super(); } },
        location: {assign: url => { next = url; }},
        fetch: async (url, {body}) => {
            const action = body.get('action') || 'prepare';
            actions.push(action);
            if (action === 'prepare') assert.equal(body.get('ids'), '1,3');
            return {ok: true, json: async () => ({
                action: '/action/', detail: '/detail/', finished: action === 'process',
                totals: {blogs: 2, posts: 20, pages: 0, images: 0, comments: 0, excluded_changed: 0},
            })};
        },
    });
    for (const name of ['review', 'campaign']) {
        const template = path.join(__dirname, '../../templates/partials/moderation_' + name + '_script.html');
        vm.runInContext(fs.readFileSync(template, 'utf8').match(/<script>([\s\S]*?)<\/script>/)[1], context);
    }
    const submit = new Event('submit');
    boxes[1].checked = false;
    await bar.dispatchEvent(submit);
    assert.equal(dialog.visible, true);
    assert.match(get('review-impact').textContent, /1 unchecked/);
    assert.deepEqual(actions, ['prepare']);
    await get('campaign-cancel').dispatchEvent(new Event('click'));
    assert.equal(dialog.visible, false);
    assert.equal(next, undefined);
    await bar.dispatchEvent(submit);
    await form.dispatchEvent(submit);
    assert.deepEqual(actions, ['prepare', 'cancel', 'prepare', 'confirm', 'process']);
    assert.equal(next, '?after=90:10');
});
