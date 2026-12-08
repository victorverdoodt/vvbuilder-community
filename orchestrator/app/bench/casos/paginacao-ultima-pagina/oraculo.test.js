import { test } from 'node:test'
import assert from 'node:assert/strict'
import { get, withServer } from './apoio.js'

test('caso: paginas conta a página incompleta', () =>
  withServer(async (base) => {
    const r = await (await get(base, '/pedidos?tamanho=2&pagina=1')).json()
    assert.equal(r.paginas, 4)
    assert.equal((await (await get(base, '/pedidos?tamanho=7')).json()).paginas, 1)
    assert.equal((await (await get(base, '/pedidos?tamanho=5&status=pago')).json()).paginas, 1)
    const ultima = await (await get(base, '/pedidos?tamanho=2&pagina=4')).json()
    assert.deepEqual(ultima.itens.map((p) => p.id), ['1007'])
  }))
