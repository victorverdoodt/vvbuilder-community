import { test } from 'node:test'
import assert from 'node:assert/strict'
import { post, total, withServer } from './apoio.js'

test('caso: valores em centavos exatos', () =>
  withServer(async (base) => {
    assert.deepEqual(await total(base, [{ produto: 'P1', quantidade: 1 }, { produto: 'P2', quantidade: 1 }, { produto: 'P5', quantidade: 1 }]), { subtotal: 15.3, desconto: 0, frete: 15, total: 30.3 })
    assert.deepEqual(await total(base, [{ produto: 'P5', quantidade: 3 }]), { subtotal: 0.3, desconto: 0, frete: 15, total: 15.3 })
    assert.deepEqual(await total(base, [{ produto: 'P2', quantidade: 3 }], 'DEZ'), { subtotal: 6.9, desconto: 0.69, frete: 15, total: 21.21 })
    const pedido = await (await post(base, '/pedidos', { cliente: 'Hugo', itens: [{ produto: 'P5', quantidade: 7 }] })).json()
    assert.equal(pedido.subtotal, 0.7)
    assert.equal(pedido.total, 15.7)
  }))
