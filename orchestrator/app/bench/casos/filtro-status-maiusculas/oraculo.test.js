import { test } from 'node:test'
import assert from 'node:assert/strict'
import { get, withServer } from './apoio.js'

test('caso: status sem diferença de maiúsculas', () =>
  withServer(async (base) => {
    for (const s of ['Pago', 'PAGO', 'pago']) {
      const res = await get(base, `/pedidos?status=${s}`)
      assert.equal(res.status, 200, s)
      assert.deepEqual((await res.json()).itens.map((p) => p.id), ['1001', '1004', '1006'], s)
    }
    assert.equal((await (await get(base, '/pedidos?status=Enviado')).json()).total, 2)
  }))
