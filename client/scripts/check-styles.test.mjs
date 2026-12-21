// @vitest-environment node
import {describe,it,expect} from 'vitest';
import {readFile} from 'node:fs/promises';
import {checkStyles} from './check-styles.mjs';
describe('release stylesheet protection',()=>{
 it('resolves every production CSS module before verifying required styles',async()=>{await expect(checkStyles(await readFile(new URL('../src/style.css',import.meta.url),'utf8'))).resolves.toBeUndefined();});
 it('rejects an undefined design token that would silently fall back in the browser',async()=>{
  const css=await readFile(new URL('../src/style.css',import.meta.url),'utf8');
  await expect(checkStyles(css+'\n.reader { color: var(--missing-caption-color); }')).rejects.toThrow(/Undefined CSS tokens/);
 });
 it('rejects an unlayered default stylesheet that would override component styles',async()=>{
  const css=await readFile(new URL('../src/style.css',import.meta.url),'utf8');
  await expect(checkStyles(css.replace(' layer(base)',''))).rejects.toThrow(/Unlayered stylesheet/);
 });
 it('rejects a changed cascade order before packaging',async()=>{
  const css=await readFile(new URL('../src/style.css',import.meta.url),'utf8');
  await expect(checkStyles(css.replace('tokens, base, features','tokens, features, base'))).rejects.toThrow(/cascade order/);
 });
 it('rejects a missing feature stylesheet before packaging',async()=>{
  await expect(checkStyles('@import "./styles/missing-feature.css";')).rejects.toThrow();
 });
 it('rejects a JavaScript overwrite and a valid but truncated stylesheet',async()=>{
  await expect(checkStyles('import React from "react"; const state = { enabled: true };')).rejects.toThrow();
  await expect(checkStyles(':root { color: white; }')).rejects.toThrow(/Required caption style/);
 });
});
