// 只测试纯文本解析，不需要安装前端库或浏览器。
const test = require("node:test");
const assert = require("node:assert/strict");
const {answerParts} = require("../src/kaiji/web_static/answer.js");
const url = "https://github.com/python/cpython/blob/example/Doc/library/sqlite3.rst#L259-L263";
const sources = [{url:"https://example.org/earlier"},{url}];

test("跨版本答复中的加粗、行内代码和原文按钮保持独立", () => {
  const parts = answerParts("**3.12 有 \x60autocommit\x60** [原文链接](" + url + ")",sources);
  assert.deepEqual(parts,[
    {kind:"strong",children:[{kind:"text",value:"3.12 有 "},{kind:"code",value:"autocommit"}]},
    {kind:"text",value:" "},{kind:"reference",index:1}
  ]);
});

test("只把本轮原文变为引用并保留标点", () => {
  assert.deepEqual(answerParts(url + ".",sources),[{kind:"reference",index:1},{kind:"text",value:"."}]);
  for (const value of [url+"1","[提交](javascript:alert(1))","<img onerror=alert(1)>","https://example.org/missing"]) {
    assert.deepEqual(answerParts(value,sources),[{kind:"text",value}]);
  }
  assert.deepEqual(answerParts(url,[]),[{kind:"text",value:url}]);
  assert.deepEqual(answerParts("\x60<img src=x>\x60",sources),[{kind:"code",value:"<img src=x>"}]);
});

test("历史录制里的多行代码不产生可点击链接", () => {
  const sample = "print('sample')\n# " + url;
  const fenced = "\x60\x60\x60python\n" + sample + "\n\x60\x60\x60";
  assert.deepEqual(answerParts(fenced,sources),[{kind:"block",value:sample}]);
  assert.deepEqual(answerParts(fenced + "\n" + url,sources).at(-1),{kind:"reference",index:1});
});
