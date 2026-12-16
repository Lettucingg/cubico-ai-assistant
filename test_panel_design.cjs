/* NODE_PATH=/path/to/node_modules node test_panel_design.cjs (jsdom is a test dependency). */
const assert=require('node:assert/strict'),fs=require('node:fs'),{JSDOM}=require('jsdom');
const html=fs.readFileSync('app/static/panel-nuevo-diseno.html','utf8');
const dom=new JSDOM(html,{url:'https://panel.test/admin',runScripts:'outside-only',pretendToBeVisual:true}),w=dom.window,d=w.document;
const minimalStyle=d.createElement('style');minimalStyle.textContent=fs.readFileSync('app/static/chat-minimal.css','utf8');d.head.append(minimalStyle);
w.TextEncoder=TextEncoder;w.TextDecoder=TextDecoder;w.scrollTo=()=>{};w.matchMedia=()=>({matches:false});w.HTMLElement.prototype.scrollIntoView=()=>{};
w.URL.createObjectURL=()=> 'blob:test';w.URL.revokeObjectURL=()=>{};w.requestAnimationFrame=cb=>cb();
const fixtures={
 conversaciones:[{telefono:'5071',nombre:'Lissete',tiene_no_leidos:true,necesita_atencion_humana:false,ultimo_mensaje_cliente:{id:1,contenido:'Hola',timestamp:new Date().toISOString()},ultimo_mensaje:{contenido:'Hola'}},{telefono:'5072',nombre:'Cliente',tiene_no_leidos:false,necesita_atencion_humana:true,motivo_escalamiento:'Revisar caso',ultimo_mensaje_cliente:{id:2,contenido:'Consulta',timestamp:new Date().toISOString()}}],
 solicitudes:[{telefono:'5071',nombre:'Lissete',tipo:'retiro',pago_reportado:true,pago_confirmado:false,requiere_verificacion:true,requiere_factura:true,actualizado_en:new Date().toISOString(),monto_reportado:2.4},{telefono:'5072',nombre:'Cliente',tipo:'domicilio',direccion:'Calle de prueba',actualizado_en:new Date().toISOString()}],
 oportunidades:[{id:1,empresa:'Arthur',estado:'nueva',telefono:'5071',resumen:'Envíos de libros',actualizada_en:new Date().toISOString()},{id:2,empresa:'Otra empresa',estado:'en_revision',telefono:'5072',resumen:'Cotización'}],
 resumen:{conversaciones_hoy:2,atencion_humana:1,retiros:1,domicilios:1,pagos_pendientes:1,listos:0,oportunidades_activas:2,tokens_totales:10,costo_usd:0.01},
 uso:{conversaciones:2,costo_usd:.03,tokens_totales:30,input_tokens:20,output_tokens:10,chats:[],dias:[{fecha:'2026-10-04',costo_usd:.01},{fecha:'2026-10-05',costo_usd:.02}]},
 perfil:{usuario:'alexander',nombre:'Alex',foto:null},
 'informes-diarios':[{id:1,tipo:'mañana',creado_en:new Date().toISOString(),contenido:'Informe de prueba'},{id:2,tipo:'tarde',creado_en:'2020-01-01T22:00:00Z',contenido:'Informe anterior'}]
};
let archived=[],posts=[],publicTracking=false;
w.fetch=async(url,options={})=>{const path=new URL(url).pathname;let data;
 if(options.method==='POST')posts.push(path);
 if(path==='/panel/perfil'&&options.method==='PUT')fixtures.perfil=JSON.parse(options.body);
 if(path==='/panel/perfil/contrasena')data={status:'ok'};
 else
 if(path.startsWith('/panel/oportunidad/')&&options.method==='POST'){const item=fixtures.oportunidades.find(o=>o.id===Number(path.split('/').at(-1)));Object.assign(item,JSON.parse(options.body));data=item;}
 else if(path.startsWith('/panel/asistente/')&&publicTracking)data={telefono:path.split('/').at(-1),privado:true,codigo_cliente:null,alcance:'tracking_publico',consultado_en:new Date().toISOString(),respuesta:'Tracking recibido en Miami',borrador:'El último registro indica Miami.',datos:{trackings:[{tracking:'9261290416110741315371',estado_publico:'Recibido en Miami'}]}};
 else if(path.startsWith('/panel/asistente/'))data={telefono:path.split('/').at(-1),privado:true,codigo_cliente:'CBC-1',consultado_en:new Date().toISOString(),respuesta:'Saldo total: $10.00',borrador:'Tu saldo total pendiente es de $10.00.',datos:{}};
 else if(path==='/panel/push/prueba')data={configurado:true,enviadas:1,eliminadas:0};
 else if(path==='/panel/alertas/papelera')data=archived;
 else if(path==='/panel/alertas/archivar'){data={...JSON.parse(options.body),id:archived.length+1,usuario:'alexander',creado_en:new Date().toISOString()};archived.push(data)}
 else if(path.match(/alertas\/\d+\/restaurar/)){archived=archived.filter(a=>a.id!==Number(path.split('/').at(-2)));data={restaurada:true}}
 else if(path.startsWith('/panel/conversacion/'))data={contexto_atencion:path.endsWith('5072')?{categoria:'Tracking pendiente',motivo:'Consulta fallida',pasos:['Verificar el tracking real'],borrador:'Necesito verificar el estado.',nota:'Solo guía interna'}:null,historial:[{role:'user',content:'Hola',timestamp:new Date().toISOString()}]};
 else if(path==='/panel/incidencias')data={incidencias:[],usuarios:['alexander','luis']};
 else if(path==='/panel/conexiones-ia')data={conexiones:[]};
 else data=fixtures[path.split('/').at(-1)]||{};
 return {ok:true,status:200,json:async()=>structuredClone(data)};
};
for(const f of ['payment-allocation.js','receipt-review.js','start-chat.js','panel-personalization.js','panel-mobile-layout.js','chat-text-editor.js','app-release.js','operational-context.js','bot-cost-analytics.js','daily-report.js','alert-management.js','internal-assistant.js','opportunity-drag.js','chat-location.js','chat-rewrite.js','location-settings.js','team-tools.js'])w.eval(fs.readFileSync('app/static/'+f,'utf8'));
const inline=html.match(/<script>\s*([\s\S]*?)<\/script>/)[1];new Function(inline);
w.eval(inline+`\nwindow.seedDesign=()=>{creds='test';usuarioActual='alexander';document.querySelector('.app').style.display='grid';document.getElementById('login-overlay').style.display='none';};`);
const tick=()=>new Promise(setImmediate);
(async()=>{
 w.seedDesign();assert.equal(d.getElementById('chat-welcome').hidden,false);assert.equal(w.getComputedStyle(d.querySelector('.composer')).display,'none');assert.equal(d.querySelectorAll('#chat-search').length,1);assert.equal(d.querySelector('.inbox').classList.contains('has-chat'),false);await w.refrescarPanel();
 for(const [search,shortcut] of [
   ['chat-search','.daily-shortcuts [data-chat-filter="sin_leer"]'],
   ['request-search','.daily-shortcuts [data-package-filter="payment"]']
 ]){
   const input=d.getElementById(search);
   input.value='búsqueda anterior';
   input.dispatchEvent(new w.Event('input',{bubbles:true}));
   d.querySelector(shortcut).click();
   assert.equal(input.value,'','el acceso directo abre la cola sin arrastrar búsquedas');
 }
 const chatSearch=d.getElementById('chat-search');
 const cliente={nombre:'María Pérez',codigo_cliente_verificado:'CUB-42',telefono:'+507 6123-4567'};
 for(const valor of ['maria perez','cub-42','6123 4567']){
   chatSearch.value=valor;
   chatSearch.dispatchEvent(new w.Event('input',{bubbles:true}));
   assert.equal(w.coincideBusqueda(cliente),true,valor);
 }
 chatSearch.value='';
 chatSearch.dispatchEvent(new w.Event('input',{bubbles:true}));
 w.aplicarFiltroSolicitud('all');
 w.showView('overview');

 w.showView('chats');
 assert.equal(d.querySelector('#chat-items .chat-item').dataset.telefono,'5071');
 assert.match(d.getElementById('unread-notice').textContent,/Abrir primer chat sin leer/);assert.equal(d.getElementById('chat-unread-count').textContent,'1 sin leer');assert.equal(d.getElementById('open-first-unread').hidden,false);assert.equal(d.querySelector('#chat-items .chat-item').getAttribute('aria-label'),'Abrir conversación con Lissete, sin leer');assert.ok(d.querySelector('#chat-items .chat-chevron'));
 assert.match(d.querySelector('#chat-items .chat-copy p').textContent,/Hola/);
 assert.match(d.querySelector('#chat-items .unread-label').textContent,/Sin leer/);
 d.getElementById('reading-toggle').click();assert.ok(d.body.classList.contains('reading-large'));assert.equal(w.localStorage.getItem('cubico.reading.large'),'true');
 d.getElementById('reading-toggle').click();assert.ok(!d.body.classList.contains('reading-large'));
 d.getElementById('push-test').click();await tick();await tick();assert.match(d.getElementById('push-test-status').textContent,/aceptó la prueba/);assert.equal(d.getElementById('push-test').disabled,false);

 await w.abrirChat('5072');
 const nav=d.querySelector('.sidebar'),inbox=d.querySelector('.inbox');nav.getBoundingClientRect=()=>({height:90,top:400});inbox.getBoundingClientRect=()=>({top:150});w.matchMedia=()=>({matches:true});w.visualViewport={height:844,offsetTop:0,scale:1,addEventListener(){}};w.showView('opportunities');const layout=w.CubicoMobileLayout.init();layout.update();assert.equal(nav.style.top,'auto');assert.equal(nav.style.bottom,'0px');w.showView('chats');layout.update();assert.equal(inbox.style.getPropertyValue('--mobile-inbox-height'),'844px');w.visualViewport.height=620;layout.update();assert.equal(nav.style.top,'auto');assert.equal(nav.style.bottom,'0px');w.innerHeight=620;const editor=d.getElementById('message-input');editor.disabled=false;editor.focus();layout.update();assert.ok(d.body.classList.contains('chat-editor-open'));assert.ok(d.body.classList.contains('chat-keyboard-open'));assert.equal(inbox.style.getPropertyValue('--editor-viewport-height'),'620px');w.visualViewport.offsetTop=120;w.visualViewport.height=400;layout.update();assert.equal(inbox.style.getPropertyValue('--editor-viewport-top'),'120px');assert.equal(inbox.style.getPropertyValue('--editor-viewport-height'),'400px');d.getElementById('chat-editing-done').click();layout.update();assert.equal(d.body.classList.contains('chat-editor-open'),false);assert.equal(d.body.classList.contains('chat-keyboard-open'),false);w.matchMedia=()=>({matches:false});layout.update();assert.equal(nav.style.top,'');assert.equal(nav.style.bottom,'');w.showView('overview');

 assert.equal(d.getElementById('nav-count-chats'),null);assert.equal(d.getElementById('chat-total-count').textContent,'2');
 d.querySelector('[data-chat-filter-tab="sin_leer"]').click();assert.equal(d.querySelectorAll('#chat-items .chat-item').length,1);
 d.querySelector('[data-chat-filter-tab="humano"]').click();assert.equal(d.querySelector('#chat-items .chat-name b').textContent,'Cliente');
 d.querySelector('[data-chat-filter-tab="todas"]').click();w.showView('chats');d.getElementById('open-first-unread').click();await tick();await tick();assert.equal(d.getElementById('conv-name').textContent,'Lissete');assert.equal(d.getElementById('chat-welcome').hidden,true);assert.notEqual(w.getComputedStyle(d.querySelector('.composer')).display,'none');assert.ok(d.querySelector('.inbox').classList.contains('has-chat'));await w.abrirChat('5071');
 assert.equal(w.puedeMarcarLeido('5071'),true);w.showView('overview');assert.equal(w.puedeMarcarLeido('5071'),false);w.showView('chats');
 Object.defineProperty(d,'hidden',{configurable:true,value:true});assert.equal(w.puedeMarcarLeido('5071'),false);const readBefore=posts.filter(p=>p.includes('/marcar-leido/')).length;await w.recargarHistorialActivo();assert.equal(posts.filter(p=>p.includes('/marcar-leido/')).length,readBefore);Object.defineProperty(d,'hidden',{configurable:true,value:false});assert.equal(w.puedeMarcarLeido('other'),false);

 await w.abrirChat('5072');assert.equal(d.getElementById('attention-guide').hidden,false);assert.match(d.getElementById('attention-guide').textContent,/Verificar el tracking real/);assert.match(d.getElementById('attention-guide').textContent,/Necesito verificar/);await w.abrirChat('5071');assert.equal(d.getElementById('attention-guide').hidden,true);assert.equal(d.getElementById('attention-guide').textContent,'');
 assert.equal(d.getElementById('message-input').tagName,'TEXTAREA');
 d.getElementById('message-input').value='Primera línea\nSegunda línea';d.getElementById('message-input').dispatchEvent(new w.Event('input'));d.getElementById('draft-select-all').click();assert.equal(d.getElementById('message-input').selectionEnd,'Primera línea\nSegunda línea'.length);await w.abrirChat('5072');await w.abrirChat('5071');assert.equal(d.getElementById('message-input').value,'Primera línea\nSegunda línea');d.getElementById('message-input').value='';d.getElementById('message-input').dispatchEvent(new w.Event('input'));
 d.getElementById('chat-actions-toggle').click();assert.equal(d.getElementById('customer-panel').getAttribute('role'),'dialog');assert.ok(d.getElementById('customer-backdrop').classList.contains('open'));
 d.getElementById('customer-close').click();assert.ok(!d.getElementById('customer-panel').classList.contains('mobile-open'));
 w.showView('packages');await tick();assert.equal(d.querySelectorAll('.request-card').length,2);
 d.querySelector('.open-case').click();assert.ok(d.querySelector('.payment-panel').classList.contains('has-case'));assert.equal(d.querySelector('[data-action="confirmar_pago"]').disabled,true);
 d.getElementById('case-close').click();assert.ok(!d.querySelector('.payment-panel').classList.contains('has-case'));
 w.aplicarFiltroSolicitud('delivery');assert.equal(d.querySelectorAll('.request-card').length,1);
 w.showView('opportunities');await tick();assert.equal(d.querySelectorAll('.opportunity-column').length,3);
 d.querySelector('.opportunity-item').click();assert.ok(d.querySelector('.opportunity-layout').classList.contains('has-opportunity'));
 assert.ok(d.querySelector('.lead-heading #opportunity-close svg'));assert.equal(d.querySelector('.lead-heading #opportunity-close').getAttribute('aria-label'),'Cerrar detalle de oportunidad');d.getElementById('opportunity-close').click();assert.ok(!d.querySelector('.opportunity-layout').classList.contains('has-opportunity'));
 w.aplicarFiltroOportunidad('new');assert.equal(d.querySelectorAll('.opportunity-column').length,1);assert.ok(d.getElementById('opportunity-items').classList.contains('single-stage'));assert.equal(d.getElementById('opportunity-items').style.getPropertyValue('--opportunity-columns'),'1');
 assert.equal(w.tituloOportunidad({empresa:'Proveedorpro (https://proveedorpro.com/app/products)'}),'Proveedorpro');
 w.aplicarFiltroOportunidad('active');assert.equal(d.getElementById('opportunity-items').classList.contains('single-stage'),false);assert.equal(d.getElementById('opportunity-items').style.getPropertyValue('--opportunity-columns'),'3');
 const movedCard=d.querySelector('.opportunity-item[data-id="1"]');movedCard.querySelector('.opportunity-drag-handle').dispatchEvent(new w.KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true,cancelable:true}));await tick();await tick();assert.equal(fixtures.oportunidades.find(o=>o.id===1).estado,'en_revision');assert.equal(d.querySelector('.opportunity-item[data-id="1"]').closest('.opportunity-column').dataset.dropState,'en_revision');assert.equal(posts.filter(p=>p==='/panel/oportunidad/1').length,1);assert.match(d.getElementById('opportunity-move-status').textContent,/movida/);

 w.showView('costs');await tick();assert.ok(d.querySelector('#cost-chart polyline'));
 w.showView('settings');await w.cargarPerfilCuenta();assert.equal(d.getElementById('account-name').value,'Alex');d.getElementById('account-name').value='Alexander Cúbico';d.getElementById('account-profile-form').dispatchEvent(new w.Event('submit',{cancelable:true}));await tick();assert.equal(d.getElementById('account-profile-status').textContent,'Perfil guardado.');assert.match(d.getElementById('settings-shortcut').textContent,/AC/);
 d.getElementById('account-password-current').value='old-password';d.getElementById('account-password-new').value='nueva-segura-123';d.getElementById('account-password-confirm').value='diferente';d.getElementById('account-password-form').dispatchEvent(new w.Event('submit',{cancelable:true}));assert.match(d.getElementById('account-password-status').textContent,/no coinciden/);assert.equal(posts.includes('/panel/perfil/contrasena'),false);d.getElementById('account-password-confirm').value='nueva-segura-123';d.getElementById('account-password-form').dispatchEvent(new w.Event('submit',{cancelable:true}));await tick();assert.match(d.getElementById('account-password-status').textContent,/actualizada/);assert.equal(d.getElementById('account-password-new').value,'');
 d.querySelector('[data-chat-background="brand"]').click();assert.equal(d.body.dataset.chatBackground,'brand');assert.equal(w.localStorage.getItem('cubico.panel.background.v1'),'brand');
 w.CubicoPersonalization.init(d,w.localStorage);assert.equal(d.body.dataset.chatBackground,'brand');
 d.getElementById('sound-toggle').click();assert.match(d.getElementById('sound-toggle').textContent,/silenciado/);
 w.showView('overview');await w.cargarResumen();assert.equal(d.querySelectorAll('#daily-reports-list .report-preview').length,1);d.getElementById('daily-reports-history-toggle').click();assert.equal(d.getElementById('daily-reports-history').hidden,false);
 d.querySelector('#daily-reports-history .daily-report-open').click();assert.ok(d.getElementById('modal-informe-diario').classList.contains('open'));d.getElementById('daily-report-close').click();
 w.showView('alerts');await tick();d.querySelector('#alerts-list .alert-remove').click();await tick();assert.equal(archived.length,1);d.getElementById('alert-undo-button').click();await tick();assert.equal(archived.length,0);
 assert.equal(posts.filter(p=>/estado|enviar/.test(p)).length,0);
 // Image viewer can close from its reachable toolbar, keyboard, or backdrop.
 w.ampliarImagen('blob:test');assert.ok(d.getElementById('image-lightbox').classList.contains('open'));assert.equal(d.activeElement.id,'close-lightbox');assert.equal(d.getElementById('image-lightbox').getAttribute('aria-modal'),'true');d.getElementById('close-lightbox').click();assert.ok(!d.getElementById('image-lightbox').classList.contains('open'));assert.equal(d.getElementById('lightbox-image').hasAttribute('src'),false);
 w.ampliarImagen('blob:test');d.getElementById('close-lightbox').dispatchEvent(new w.KeyboardEvent('keydown',{key:'Escape',bubbles:true}));assert.ok(!d.getElementById('image-lightbox').classList.contains('open'));w.ampliarImagen('blob:test');d.getElementById('image-lightbox').click();assert.ok(!d.getElementById('image-lightbox').classList.contains('open'));
 // Preserve multiline text, history selection, and reading position during refresh.
 await w.abrirChat('5071');const history=d.getElementById('messages');Object.defineProperty(history,'scrollHeight',{get:()=>1200,configurable:true});Object.defineProperty(history,'clientHeight',{get:()=>400,configurable:true});history.scrollTop=100;
 const selected=d.querySelector('.message-text').firstChild,range=d.createRange();range.selectNodeContents(selected);w.getSelection().removeAllRanges();w.getSelection().addRange(range);
 const refreshed=[{role:'user',content:'Primera línea\nSegunda línea <literal>',timestamp:new Date().toISOString()}];w.renderMensajes(refreshed);assert.equal(d.querySelector('.message-text').firstChild,selected);
 w.getSelection().removeAllRanges();d.dispatchEvent(new w.Event('selectionchange'));assert.equal(d.querySelector('.message-text').textContent,refreshed[0].content);assert.equal(history.scrollTop,100);assert.equal(d.querySelector('.message-text literal'),null);let messageCopied;Object.defineProperty(w.navigator,'clipboard',{value:{writeText:async text=>messageCopied=text},configurable:true});d.querySelector('[data-copy-message]').click();await tick();assert.equal(messageCopied,refreshed[0].content);
 // A slow POST, double tap and uncertain retry must reuse one request ID.
 await w.abrirChat('5071');const oldFetch=w.fetch, attempts=[];let release;
 w.fetch=(url,options={})=>{if(options.method==='POST'&&url.includes('/panel/enviar-texto/')){attempts.push(JSON.parse(options.body));return new Promise(resolve=>release=resolve)}return oldFetch(url,options)};
 d.getElementById('message-input').value='Hola\nMensaje de dos líneas';const first=w.enviarMensaje();await w.enviarMensaje();assert.equal(d.getElementById('send-feedback').hidden,false);assert.equal(d.getElementById('send').getAttribute('aria-busy'),'true');assert.match(d.getElementById('send-feedback-text').textContent,/Enviando a WhatsApp/);assert.equal(attempts.length,1);assert.equal(attempts[0].mensaje,'Hola\nMensaje de dos líneas');assert.equal(d.getElementById('message-input').readOnly,true);await w.recargarConversaciones();assert.equal(d.getElementById('send').disabled,true);assert.equal(d.getElementById('message-input').readOnly,true);
 release({ok:false,json:async()=>({detail:'Conexión interrumpida'})});await first;assert.match(d.getElementById('send-feedback-text').textContent,/texto se conserva/);assert.equal(d.getElementById('send').getAttribute('aria-busy'),'false');
 const retry=w.enviarMensaje();assert.equal(attempts.length,2);assert.equal(attempts[1].request_id,attempts[0].request_id);
 release({ok:true,json:async()=>({status:'ok'})});await retry;assert.equal(d.getElementById('message-input').value,'');assert.equal(d.getElementById('send').disabled,false);assert.match(d.getElementById('send-feedback-text').textContent,/WhatsApp aceptó/);assert.equal(d.getElementById('send').getAttribute('aria-busy'),'false');
 w.fetch=oldFetch;
 // Accepting a POST unlocks immediately, even if history refresh is slow.
 const postGates=[],historyGates=[];w.fetch=(url,options={})=>{if(options.method==='POST'&&url.includes('/panel/enviar-texto/'))return new Promise(resolve=>postGates.push(resolve));if(!options.method&&url.includes('/panel/conversacion/'))return new Promise(resolve=>historyGates.push(resolve));return oldFetch(url,options)};
 const success={ok:true,json:async()=>({status:'enviado'})},snapshot={ok:true,json:async()=>({historial:[{role:'user',content:'Hola'}]})};
 d.getElementById('message-input').value='Primero';const oldSend=w.enviarMensaje();postGates[0](success);await tick();assert.equal(d.getElementById('send').disabled,false);assert.equal(historyGates.length,1);
 d.getElementById('message-input').value='Segundo';const newSend=w.enviarMensaje();assert.equal(d.getElementById('send').disabled,true);historyGates[0](snapshot);await oldSend;assert.equal(d.getElementById('send').disabled,true);assert.equal(d.getElementById('send').getAttribute('aria-busy'),'true');
 postGates[1](success);await tick();historyGates[1](snapshot);await newSend;assert.equal(d.getElementById('send').disabled,false);w.fetch=oldFetch;
 await w.abrirChat('5071');d.getElementById('message-input').value='';d.getElementById('bruno-question').value='Saldo';d.getElementById('bruno-prepare').click();await tick();await tick();const sendsBefore=posts.filter(p=>p.includes('/responder')).length;assert.equal(d.getElementById('bruno-draft').value,'Tu saldo total pendiente es de $10.00.');d.getElementById('bruno-use').click();assert.equal(posts.filter(p=>p.includes('/responder')).length,sendsBefore);assert.equal(d.getElementById('message-input').value,'Tu saldo total pendiente es de $10.00.');await w.enviarMensaje();assert.equal(posts.filter(p=>p==='/panel/responder-revisado/5071').length,1);assert.equal(w.CubicoBruno.meta('5071'),undefined);
 publicTracking=true;d.getElementById('bruno-question').value='9261290416110741315371';d.getElementById('bruno-prepare').click();await tick();await tick();assert.match(d.getElementById('bruno-source').textContent,/Tracking público/);assert.match(d.getElementById('bruno-evidence').textContent,/9261290416110741315371/);const textSendsBefore=posts.filter(p=>p==='/panel/enviar-texto/5071').length;d.getElementById('bruno-use').click();assert.equal(w.CubicoBruno.meta('5071').alcance,'tracking_publico');assert.equal(posts.filter(p=>p==='/panel/enviar-texto/5071').length,textSendsBefore);await w.enviarMensaje();assert.equal(posts.filter(p=>p==='/panel/enviar-texto/5071').length,textSendsBefore+1);assert.equal(posts.filter(p=>p==='/panel/responder-revisado/5071').length,1);assert.equal(w.CubicoBruno.meta('5071'),undefined);

 fixtures.preferencias={categoria:'alertas'};await w.cargarPreferenciasAvisos();assert.equal(d.getElementById('notification-category').value,'alertas');
 d.getElementById('notification-category').value='chats';d.getElementById('notification-category').dispatchEvent(new w.Event('change'));await tick();assert.match(d.getElementById('notification-category-status').textContent,/guardada/i);

 for(const view of ['costs','overview','chats','packages','opportunities','costs','overview']){
   const button=d.querySelector('.sidebar .nav button[data-view="'+view+'"]');
   const down=new w.Event('pointerdown',{bubbles:true,cancelable:true});Object.assign(down,{pointerId:41,pointerType:'touch',isPrimary:true,clientX:20,clientY:600});button.dispatchEvent(down);
   const up=new w.Event('pointerup',{bubbles:true,cancelable:true});Object.assign(up,{pointerId:41,pointerType:'touch',isPrimary:true,clientX:20,clientY:600});button.dispatchEvent(up);
   button.dispatchEvent(new w.MouseEvent('click',{bubbles:true,cancelable:true,detail:1}));assert.equal(d.querySelector('.view.active').id,view);assert.equal(up.defaultPrevented,false);await tick();await tick();
 }
 w.renderLista(fixtures.conversaciones.map(c=>({...c,tiene_no_leidos:false})));assert.equal(d.getElementById('open-first-unread').hidden,true);assert.match(d.getElementById('chat-welcome-status').textContent,/No hay chats sin leer/);w.renderLista([]);assert.equal(d.getElementById('unread-notice').hidden,true);assert.match(d.getElementById('chat-welcome-status').textContent,/Todavía no hay conversaciones/);
 console.log('All seven panel views: filters, drawer, payment guards, requests, pipeline, costs, preferences, reports/history, archive/undo passed');dom.window.close();
})().catch(e=>{console.error(e);dom.window.close();process.exitCode=1});
