// Minimal DOM shared by the mind page tests.
module.exports = class Element extends EventTarget {
    children = [];
    classList = new Set();
    isConnected = true;
    value = '';
    constructor(tag, text, doc) {
        super();
        Object.assign(this, {tag, textContent:text ?? '', ownerDocument:doc});
    }
    append(...items) { this.children.push(...items); }
    prepend(...items) { this.children.unshift(...items); }
    replaceChildren(...items) { this.children = items; }
    setAttribute(name, value) { this[name] = value; }
    focus() {}
    get all() { return [this, ...this.children.flatMap(n => n.all)]; }
    get text() { return this.all.map(n => n.textContent).join(' '); }
    querySelector(tag) { return this.all.find(n => n.tag === tag); }
    button(label) { return this.all.find(n => n.tag === 'button' && n.textContent === label); }
};
