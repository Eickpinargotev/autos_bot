// Desde services/dashboard, con Jinja2 y Playwright para Node con Chromium instalado:
// node tests/ui/panel.cjs
const {chromium} = require('playwright');
const {execFileSync} = require('node:child_process');
const fs = require('node:fs');
const assert = require('node:assert/strict');

async function verificar(browser) {
  const {data, pages} = JSON.parse(execFileSync('python3',
    ['-B', '-m', 'tests.ui.vistas'], {encoding:'utf8', maxBuffer: 4 * 1024 * 1024}));
  data['/static/app.css'] = fs.readFileSync('src/static/app.css', 'utf8');
  data['/static/app.js'] = fs.readFileSync('src/static/app.js', 'utf8');
  data['/static/costos-historico.js'] = fs.readFileSync('src/static/costos-historico.js', 'utf8');
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', error=>errors.push(error.message));
  page.setDefaultTimeout(4500);
  // Toda la navegación y las peticiones se resuelven localmente.
  await page.route('**/*', route=>{
    const {pathname} = new URL(route.request().url());
    if (!data[pathname] || route.request().method() !== 'GET') return route.abort();
    const contentType = pathname.endsWith('.css') ? 'text/css' :
      pathname.endsWith('.js') ? 'application/javascript' : 'text/html; charset=utf-8';
    return route.fulfill({body:data[pathname], contentType});
  });

  async function load(name, width, height = width < 600 ? 844 : 768) {
    await page.setViewportSize({width, height});
    await page.goto('http://local.invalid' + pages[name]);
    if (name === 'conversaciones') await page.locator('.conv-item').first().waitFor();
  }
  const click = selector=>page.locator(selector).first().click();

  for (const colorScheme of ['light', 'dark']) {
    await page.emulateMedia({colorScheme});
    for (const width of [320, 390, 768, 1024, 1366]) {
      for (const name of Object.keys(pages)) {
        await load(name, width);
        assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),
          name+' supera el ancho de '+width+' en '+colorScheme);
      }
    }
    console.log(Object.keys(pages).length, 'vistas en cinco anchos', colorScheme);
  }

  for (const w of [320, 1366]) {
    await load('negocio', w);
    await click('[data-abre="dlg-config"]');
    await click('[data-pestana="cfg-acceso"]');
    assert.equal(await page.locator('#cfg-acceso [name=nombre]:visible').count(), 3);
    await load('costos', w);
    await page.waitForSelector('[data-costos-historico]:visible');
    await page.selectOption('[data-periodo]', '7');
    assert.equal(await page.getAttribute('[data-dia]', 'min'), '2026-12-06');
    await load('instrucciones', w);
    if (w === 320) {
      await page.waitForSelector('[data-mapa-controles]:visible');
      await click('[data-mapa-avance="1"]');
      await page.waitForSelector('[data-mapa-avance="1"]:disabled');
      await click('[data-mapa-avance="-1"]');
    }
    await click('[data-abre="editar-asesor"]');
    const editor = page.locator('#editar-asesor');
    assert(await editor.locator('.pie-editor .primario').evaluate(b=>b.getBoundingClientRect().bottom<=innerHeight));
    await editor.locator('summary').click();
    await editor.locator('[data-modelo="modelo-b"]').click();
    assert(await editor.locator('[data-esfuerzo-agente]').isDisabled());
    await page.keyboard.press('Escape');
    await click('[data-descartar]');
    await page.waitForFunction(()=>!history.state?.editor);
    assert.equal(await editor.locator('[data-modelo-valor]').inputValue(), 'recomendado');
    assert(await editor.locator('[data-esfuerzo-agente]').isEnabled());
    await load('palabras_clave', w);
    await click('[data-abre="palabra-1"]');
    await click('[data-pestana="recordatorios-1"]');
    assert(await page.locator('#recordatorios-1').isVisible());
    await click('[data-pestana="ajustes-1"]');
    await click('#ajustes-1 [data-pausa-indefinida]');
    assert(await page.locator('#pausa-horas-1').isDisabled());
    await page.fill('#palabra-txt-1','cambio');
    await page.keyboard.press('Escape');
    await click('[data-descartar]');
    await page.waitForSelector('#palabra-1',{state:'hidden'});
    assert.equal(await page.inputValue('#palabra-txt-1'),'transporte');
    assert(await page.locator('#pausa-horas-1').isEnabled());
    await page.waitForFunction(()=>!history.state?.editor);
    await load('fragmentos',w);
    await click('.desplegar-categoria');
    assert(await page.locator('#grupo-1').isHidden());
    await page.fill('#buscar-catalogo','horarios');
    assert(await page.locator('#grupo-1').isVisible());
    await click('[data-abre="nuevo-fragmento-1"]');
    await click('#nuevo-fragmento-1 [data-mensaje-agregar]');
    const filas = page.locator('#nuevo-fragmento-1 [data-lista-mensajes] textarea');
    assert.equal(await filas.count(), 2);
    await page.keyboard.press('Escape');
    await click('[data-descartar]');
    await page.waitForFunction(()=>!history.state?.editor);
    assert.equal(await filas.count(), 1);
    await load('rag', w, 540);
    await click('[data-abre="editar-1"]');
    await page.fill('#contenido-1','Texto pendiente');
    const save = page.locator('#editar-1 .pie-editor .primario').first();
    assert.equal(await save.evaluate(b=>b.form.getAttribute('action')),'/conocimiento/1');
    assert(await save.evaluate(b=>b.getBoundingClientRect().bottom<=innerHeight));
    await page.goBack();
    await click('#confirmar-salida [data-cierra]');
    assert.equal(await page.inputValue('#contenido-1'),'Texto pendiente');
    console.log('OK editores y filtros', w);
  }
  const a = '593000000001', b = '593000000002';
  const endpoint = id => '/conversaciones/whatsapp/' + id;
  data[endpoint(b)] = data[endpoint(a)].replaceAll(a,b);
  await load('conversaciones',1366);
  await page.fill('#buscar-chat', '593');
  await page.press('#buscar-chat', 'Enter');
  await page.waitForSelector('[data-consulta="593"]');
  await click('[data-conv-clave="whatsapp:'+a+'"]');
  await page.fill('#respuesta-'+a, 'Borrador A');
  await click('[data-conv-clave="whatsapp:'+b+'"]');
  await page.waitForSelector('#respuesta-'+b);
  assert.equal(await page.inputValue('#respuesta-'+b),'');
  await page.goBack();
  await page.waitForSelector('#respuesta-'+a);
  assert.equal(await page.inputValue('#respuesta-'+a),'Borrador A');
  assert.equal(new URL(page.url()).searchParams.get('q'),'593');
  let release;
  const pending = new Promise(resolve=>{release=resolve});
  await page.route('**'+endpoint(b)+'?*', async route=>{
    await pending;
    await route.fulfill({body:data[endpoint(b)],contentType:'text/html'}).catch(()=>{});
  });
  const request = page.waitForRequest(req=>req.url().includes(endpoint(b)));
  await click('[data-conv-clave="whatsapp:'+b+'"]');
  await request;
  await click('[data-conv-clave="whatsapp:'+a+'"]');
  release();
  await page.waitForSelector('#respuesta-'+a);
  assert.equal(await page.locator('[data-conv-responder]').getAttribute('action'),endpoint(a)+'/responder');
  console.log('OK chat');


  await load('envios', 390);
  await click('[data-filtro-envio="en-curso"]');
  assert.equal(await page.locator('.sesion:visible').count(), 1);
  await click('a[href="/enviar"]');
  await page.route('**/enviar/destinatarios', route=>route.fulfill({
    json:{validos:1,repetidos:1,rechazados:0}
  }));
  await page.fill('#destinos', '593000000001\n593000000001');
  await click('[data-envio] button[type=submit]');
  await page.waitForSelector('[data-confirmar-envio]:enabled');
  assert.match(await page.innerText('[data-detalle-envio]'),/1 válido · 1 repetido/);
  await click('#confirmar-envio [data-cierra]');
  assert.equal(await page.inputValue('#destinos'), '593000000001\n593000000001');
  console.log('OK revisión de envío');
  await load('password', 390);
  const campos = page.locator('main [data-formulario-password]');
  await campos.locator('[name=actual]').fill('provisional-de-prueba');
  const nueva = campos.locator('[name=nueva]');
  const repetir = campos.locator('[name=repetir]');
  await nueva.fill('á🔐'.repeat(65));
  assert.match(await nueva.evaluate(campo=>campo.validationMessage), /128/);
  const definitiva = 'á🔐'.repeat(64);
  await nueva.fill(definitiva);
  await repetir.fill('otra-clave-123');
  assert.match(await repetir.evaluate(campo=>campo.validationMessage), /coinciden/);
  await repetir.fill(definitiva);
  await campos.locator('[aria-controls="nueva repetir"]').click();
  assert.equal(await nueva.getAttribute('type'), 'text');
  await campos.locator('[aria-controls="nueva repetir"]').click();
  assert.equal(await nueva.getAttribute('type'), 'password');
  assert(await campos.evaluate(formulario=>formulario.checkValidity()));
  console.log('OK cambio de contraseña en móvil');
  assert.deepEqual(errors, []);
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_PATH});
  try {
    await verificar(browser);
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
