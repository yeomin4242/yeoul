import {readFile} from 'node:fs/promises';
import {fileURLToPath} from 'node:url';
import {build} from 'esbuild';
export async function checkStyles(css){
  const entry=css;
  const result=await build({stdin:{contents:css,loader:'css',resolveDir:fileURLToPath(new URL('../src',import.meta.url))},bundle:true,write:false,logLevel:'silent',logOverride:{'css-syntax-error':'error'}});
  css=result.outputFiles[0].text;
  const defined=new Set([...css.matchAll(/(--[\w-]+)\s*:/g)].map(match=>match[1]));
  const unresolved=[...new Set([...css.matchAll(/var\(\s*(--[\w-]+)\s*\)/g)].map(match=>match[1]))].filter(name=>!defined.has(name));
  if(unresolved.length)throw new Error(`Undefined CSS tokens: ${unresolved.join(', ')}`);
  for(const selector of [':root','.window','.reader','.source-text','.translation','.select-control',':focus-visible']){
    if(!css.includes(selector))throw new Error(`Required caption style missing: ${selector}`);
  }
  // An unlayered import silently outranks every named layer, even base defaults.
  const order='tokens, base, features, controls, accessibility, responsive';
  if(!entry.includes('@layer '+order+';'))throw new Error('Required CSS cascade order missing');
  for(const rule of entry.matchAll(/@import\s+[^;]+;/g)) {
    if(!/layer\((tokens|base|features|controls|accessibility|responsive)\)/.test(rule[0]))throw new Error('Unlayered stylesheet import defeats the design system');
  }
}
if(process.argv[1]===fileURLToPath(import.meta.url)){
  await checkStyles(await readFile(new URL('../src/style.css',import.meta.url),'utf8'));
  console.log('Stylesheet syntax and required caption/focus rules verified.');
}
