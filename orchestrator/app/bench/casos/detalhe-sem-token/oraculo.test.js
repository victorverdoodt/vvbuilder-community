import { test } from 'node:test'
import assert from 'node:assert/strict'
import { get, withServer } from './apoio.js'

test('caso: detalhe do pedido exige token', () =>
  withServer(async (base) => {
    assert.equal((await fetch(`${base}/pedidos/1001`)).status, 401)
    assert.equal((await get(base, '/pedidos/1001', { Authorization: 'Bearer errado' })).status, 401)
    assert.equal((await fetch(`${base}/pedidos/9999`)).status, 401)
    assert.equal((await get(base, '/pedidos/1001')).status, 200)
  }))
