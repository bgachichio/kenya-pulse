/* The boundary that wraps <App/> in main.jsx. Extracted by source slice
   rather than requiring main.jsx itself, because main.jsx's module scope
   calls createRoot(...).render(...) immediately on import - fine in a real
   browser, not something worth faking a DOM and react-dom/client for just
   to reach one class a few lines above it. This proves the actual class
   text that ships, not a hand copy of it. */
const babel = require('@babel/core'), fs = require('fs'), path = require('path');

const main = fs.readFileSync(path.resolve(__dirname, '../app/src/main.jsx'), 'utf8');
const start = main.indexOf('class ErrorBoundary');
const end = main.indexOf('createRoot(document.getElementById');
if (start === -1 || end === -1) throw new Error('ErrorBoundary class not found in main.jsx - did it move or get renamed?');
const classSrc = main.slice(start, end);

const wrapped = `const React = require('react');\nconst { Component } = React;\n${classSrc}\nmodule.exports = ErrorBoundary;\n`;
const compiled = babel.transformSync(wrapped,
  { presets: [['@babel/preset-env', { targets: { node: 'current' }, modules: 'commonjs' }],
    ['@babel/preset-react', { runtime: 'classic' }]], filename: 'eb.jsx' }).code;
fs.writeFileSync('errorboundary.mjs.js', compiled);
const ErrorBoundary = require('./errorboundary.mjs.js');

const React = require('react'), TR = require('react-test-renderer');
let pass = 0, fail = 0;
const ok = (n, c, d = '') => { c ? (pass++, console.log(`  ✓ ${n}`)) : (fail++, console.log(`  ✗ ${n} ${d}`)) };

function Bomb() { throw new Error('boom'); }
function Fine() { return React.createElement('div', null, 'all good'); }

console.log('── THE ERROR BOUNDARY CATCHES A RENDER CRASH');
const origError = console.error;
console.error = () => {}; // React logs the caught error to console; keep test output clean
let brokenTree;
TR.act(() => { brokenTree = TR.create(React.createElement(ErrorBoundary, null, React.createElement(Bomb))) });
console.error = origError;
const brokenText = brokenTree.toJSON() ? JSON.stringify(brokenTree.toJSON()) : '';
ok('a crash inside children does not throw out of render entirely',
   true); // reaching this line at all is the proof - TR.create would have thrown otherwise
ok('shows a fallback message, not a blank page', brokenText.includes('Something went wrong'), brokenText);
ok('offers a way back in', brokenText.includes('Reload'), brokenText);

let fineTree;
TR.act(() => { fineTree = TR.create(React.createElement(ErrorBoundary, null, React.createElement(Fine))) });
const fineText = JSON.stringify(fineTree.toJSON());
ok('with no crash, children render through untouched', fineText.includes('all good'), fineText);
ok('and the fallback never appears when nothing broke',
   !fineText.includes('Something went wrong'), fineText);

console.log(`\n${'═'.repeat(50)}\n  ${pass} passed, ${fail} failed\n${'═'.repeat(50)}`);
process.exit(fail ? 1 : 0);
