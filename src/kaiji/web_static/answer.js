"use strict";

// 只识别短行内样式。所有自由文本最终写入文本节点，链接只能指向当前答复提供的原文序号。
function answerParts(text, sources) {
  const parts = [];
  let cursor = 0;
  // 代码块中的链接和标记只是示例文本，不生成交互元素。
  for (const block of text.matchAll(/^\x60{3}[\w+-]*[ \t]*\r?\n([\s\S]*?)\r?\n\x60{3}[ \t]*\r?$/gm)) {
    parts.push(...inlineParts(text.slice(cursor,block.index),sources));
    parts.push({kind:"block",value:block[1]});
    cursor = block.index + block[0].length;
  }
  return parts.concat(inlineParts(text.slice(cursor),sources));
}

function inlineParts(text, sources, allowStrong = true) {
  const refs = new Map(sources.map((source,index) => [source.url,index]));
  const parts = [];
  const plain = value => {if (value) parts.push({kind:"text",value});};
  const tokens = /\x60([^\x60\n]+)\x60|\*\*([^*\n]+)\*\*|\[([^\]\n]{1,160})\]\((https?:\/\/[^\s()<>]+)\)|https?:\/\/[^\s\][()<>，。！、；：\u4e00-\u9fff）【】\x60"']+/gi;
  let cursor = 0;
  for (const match of text.matchAll(tokens)) {
    plain(text.slice(cursor,match.index));
    cursor = match.index + match[0].length;
    const [token,code,bold,label,link] = match;
    if (code) {
      parts.push({kind:"code",value:code});
    } else if (bold && allowStrong) {
      parts.push({kind:"strong",children:inlineParts(bold,sources,false)});
    } else {
      const url = link || token.replace(/[.,;:!*]+$/,"");
      if (!refs.has(url)) {
        plain(token);
        continue;
      }
      // 引用按钮只携带序号。页面不会使用模型写出的链接文字、事件或 URL 属性。
      parts.push({kind:"reference",index:refs.get(url)});
      if (!label) plain(token.slice(url.length));
    }
  }
  plain(text.slice(cursor));
  return parts;
}

if (typeof module !== "undefined") module.exports = {answerParts};
