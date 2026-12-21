const {test} = require("node:test");
const assert = require("node:assert/strict");
test("agent controls respect task state",async () => {
    const {workActions} = await import("../apps/web/mind-resources.js");
    assert.deepEqual(workActions("running"), ["hold","cancel"]);
    assert.deepEqual(workActions("waiting"), ["resume","cancel"]);
    assert.deepEqual(workActions("done"), []);
    assert.deepEqual(workActions("unknown"), []);
});

test("batch requests keep selection, time and idempotency key", async () => {
    const {readRequest} = await import("../apps/web/mind-resources.js");
    assert.deepEqual(readRequest("k",["a","b"],""), {key:"k", tools:["a","b"]});
    const future = new Date(Date.now()+60000).toISOString();
    assert.equal(readRequest("k",["a"],future).when,future);
    for (const args of [[[],""],[["a","a"],""],[["a"],"invalid"],[["a"],"2000-01-01"],[Array.from("abcdef"),""]]) {
        assert.equal(readRequest("k", ...args), null);
    }
});

test("public keyword and notification are explicit and bounded", async () => {
    const {readRequest} = await import("../apps/web/mind-resources.js");
    assert.deepEqual(readRequest("k", [], "", "  公开题目 ", true),
        {key:"k", tools:[], topics:["公开题目"], deliver:true});
    assert.equal(readRequest("k", [], "", "  ", true), null);
    assert.deepEqual(readRequest("k", ["local"], "", "公开一\n公开二\r\n"),
        {key:"k",tools:["local"],topics:["公开一","公开二"]});
    assert.equal(readRequest("k", [], "", "重复\n重复"),null);
    assert.equal(readRequest("k", ["1","2","3","4","5"], "", "topic"), null);
});
