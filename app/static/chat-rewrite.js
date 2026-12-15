(function(root){
 'use strict';
 const assisted=new Set(), $=id=>root.document.getElementById(id);
 let epoch=0, undo=null;
 function reset(){
   epoch++; undo=null;
   const button=$('rewrite-text');
   if(button){button.disabled=false;button.textContent='Corregir'}
 }
 function init(config){
   const button=$('rewrite-text'),input=config.getInput();
   function apply(text){
     config.onUse(text);
     input.focus({preventScroll:true});
     input.setSelectionRange(text.length,text.length);
   }
   button.onclick=async()=>{
     if(button.disabled)return;
     const phone=config.getPhone(),session=config.getSession(),original=input.value;
     if(!phone||input.disabled||input.readOnly)return;
     if(undo && undo.phone===phone && undo.session===session && undo.text===original){
       if(!undo.assisted)assisted.delete(phone);
       apply(undo.original);reset();return;
     }
     reset();
     if(!original.trim()){input.focus();config.notify('Escribe primero el mensaje que quieres corregir.');return}
     const token=epoch;
     button.disabled=true;button.textContent='Corrigiendo…';
     try{
       const r=await config.request(phone,{mensaje:original});
       const result=await r.json();
       if(token!==epoch||phone!==config.getPhone()||session!==config.getSession()||
          input.disabled||input.readOnly||input.value!==original)return;
       if(!r.ok)throw Error(typeof result.detail==='string'?result.detail:'No se pudo corregir el texto.');
       const text=result.borrador;
       if(result.telefono!==phone||result.enviado!==false||typeof text!=='string'||!text.trim())
         throw Error('No se pudo validar la corrección.');
       if(text===original){config.notify('El texto ya está bien.');return}
       undo={phone,session,original,text,assisted:assisted.has(phone)};
       assisted.add(phone);
       $('bruno-panel').open=false;
       apply(text);
     }catch(e){if(token===epoch)config.notify(e.message||'No se pudo corregir. Tu texto se conserva.')}
     finally{if(token===epoch){button.disabled=false;button.textContent=undo?'Deshacer':'Corregir'}}
   };
   input.addEventListener('input',()=>{reset();if(!input.value.trim())assisted.delete(config.getPhone())});
   return {reset};
 }
 root.CubicoRewrite={init,reset,isAssisted:phone=>assisted.has(phone),
   sent(phone){assisted.delete(phone);if(undo?.phone===phone)reset()},
   clear(){assisted.clear();reset()}};
})(window);
