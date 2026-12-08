import { test } from 'node:test'
import assert from 'node:assert/strict'
import { total, withServer } from './apoio.js'

test('caso: frete grátis a partir de 200', () =>
  withServer(async (base) => {
    assert.deepEqual(await total(base, [{ produto: 'P4', quantidade: 4 }]), { subtotal: 200, desconto: 0, frete: 0, total: 200 })
    const quase = await total(base, [{ produto: 'P4', quantidade: 3 }, { produto: 'P1', quantidade: 3 }, { produto: 'P5', quantidade: 9 }])
    assert.equal(quase.subtotal, 189.6)
    assert.equal(quase.frete, 15)
  }))
