const {test} = require("node:test");
const assert = require("node:assert/strict");
test("only verified wardrobe IDs can address an image", async () => {
    const {appearancePreview} = await import("../apps/web/workspace.js");
    assert.equal(appearancePreview("sage"), "/v2/identity/style/preview/sage");
    for(const id of ["../profile","data:text/html,x","/","?token",null]) assert.equal(appearancePreview(id),null);
});
