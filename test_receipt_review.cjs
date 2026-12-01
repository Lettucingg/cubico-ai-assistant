const assert=require('node:assert/strict'),fs=require('node:fs'),{JSDOM}=require('jsdom');
const {window}=new JSDOM('<div id="receipts"></div>',{runScripts:'outside-only'});
window.eval(fs.readFileSync('app/static/receipt-review.js','utf8'));
const container=window.document.getElementById('receipts'), opened=[];
const escape=s=>String(s).replaceAll('"','&quot;');
const review=window.CubicoReceiptReview;
review.render(container,[
  {id:'old', monto:4, metodo:'Transferencia bancaria', referencia:'REF-A'},
  {id:'new', monto:6, metodo:'ACH', referencia:''}
],escape,()=>{},id=>opened.push(id),()=>{});
assert.equal(review.read(container).valid,false);
for(const input of container.querySelectorAll('[data-receipt-selected]'))input.checked=true;
assert.equal(review.read(container).total,10);
assert.equal(review.read(container).valid,false);
container.querySelectorAll('[data-receipt-reference]')[1].value='REF-B';
assert.equal(review.read(container).valid,true);
assert.equal(review.read(container).selected.map(i=>i.referencia).join(','),'REF-A,REF-B');
container.querySelectorAll('[data-receipt-image]')[1].click();
assert.deepEqual(opened,['new']);
window.close();
