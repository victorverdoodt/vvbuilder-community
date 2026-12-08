import { test } from 'node:test'
import assert from 'node:assert/strict'
import { total, withServer } from './apoio.js'

test('caso: cupom percentual só sobre os produtos', () =>
  withServer(async (base) => {
    assert.deepEqual(await total(base, [{ produto: 'P1', quantidade: 2 }], 'DEZ'), { subtotal: 25.8, desconto: 2.58, frete: 15, total: 38.22 })
    assert.deepEqual(await total(base, [{ produto: 'P3', quantidade: 2 }], 'dez'), { subtotal: 299.8, desconto: 29.98, frete: 0, total: 269.82 })
  }))
