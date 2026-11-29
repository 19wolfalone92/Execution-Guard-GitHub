const {test}=require("node:test");
const assert=require("node:assert/strict");
const {total}=require("./dist/engine.js");
test("sum including signed values",()=>assert.equal(total([3,-2,7]),8));
test("empty",()=>assert.equal(total([]),0));
