/* Operator review: each transfer retains its own amount and reference. */
(function(root){
  function amount(value){
    const v=String(value??'').trim().replace(',','.');
    if(!/^\d+(?:\.\d{1,2})?$/.test(v))return 0;
    const cents=Math.round(Number(v)*100);
    return Number.isSafeInteger(cents)?cents:0;
  }
  function render(container, receipts, esc, onChange, onImage, onArchive){
    container.hidden=!receipts.length;
    container.innerHTML=receipts.length?'<h4>Comprobantes del cliente ('+receipts.length+')</h4><p>Si recibiste el dinero, revisa el monto y la referencia antes de elegir la factura.</p>':'';
    for(const [i,r] of receipts.entries()){
      const el=container.ownerDocument.createElement('fieldset');
      el.dataset.receiptId=r.id;
      el.className='receipt-review-card';
      const method=String(r.metodo||'').trim().toLowerCase();
      const selected=method.startsWith('transferencia')||method.startsWith('ach')?'ach':method==='yappy'?'yappy':'';
      el.innerHTML='<legend>Comprobante '+(i+1)+'</legend><div class="receipt-review-body">'
        +'<label class="receipt-review-select"><input type="checkbox" data-receipt-selected> Usar este comprobante</label>'
        +'<div class="receipt-review-buttons"><button type="button" class="btn" data-receipt-image>Abrir comprobante</button><button type="button" class="btn" data-receipt-archive>Archivar comprobante</button></div>'
        +'<p class="receipt-review-date">Fecha: '+esc(r.fecha||'no legible')+'</p>'
        +'<div class="receipt-review-fields">'
        +'<label>Monto (USD)<input data-receipt-amount inputmode="decimal" value="'+esc(r.monto??'')+'"></label>'
        +'<label>Método<select data-receipt-method><option value="">Seleccionar</option><option value="ach">Transferencia bancaria</option><option value="yappy">Yappy</option></select></label>'
        +'<label>Referencia bancaria<input data-receipt-reference maxlength="150" value="'+esc(r.referencia||'')+'"></label></div></div>';
      el.querySelector('[data-receipt-selected]').checked=receipts.length===1;
      el.querySelector('[data-receipt-method]').value=selected;
      el.querySelector('[data-receipt-image]').onclick=()=>onImage(r.id);
      el.querySelector('[data-receipt-archive]').onclick=e=>onArchive(r.id,e.currentTarget);
      container.appendChild(el);
    }
    container.onchange=onChange;
  }
  function read(container){
    const selected=[...container.querySelectorAll('[data-receipt-id]')].filter(el=>el.querySelector('[data-receipt-selected]').checked).map(el=>({
      id:el.dataset.receiptId,
      monto:amount(el.querySelector('[data-receipt-amount]').value)/100,
      metodo:el.querySelector('[data-receipt-method]').value,
      referencia:el.querySelector('[data-receipt-reference]').value.trim()
    }));
    return {selected,total:selected.reduce((sum,r)=>sum+amount(r.monto),0)/100,
      valid:selected.length>0&&selected.every(r=>r.monto>0&&r.metodo&&r.referencia)};
  }
  root.CubicoReceiptReview={render,read};
})(window);
