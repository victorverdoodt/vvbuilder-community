import { test } from 'node:test'
import assert from 'node:assert/strict'
import { get, withServer } from './apoio.js'

test('caso: id malformado devolve 400', () =>
  withServer(async (base) => {
    for (const id of ['%E0%A4', '%', '100%2']) {
      const res = await get(base, `/pedidos/${id}`)
      assert.equal(res.status, 400, id)
      assert.equal(typeof (await res.json()).erro, 'string')
    }
    assert.equal((await get(base, '/pedidos/1002')).status, 200)
    assert.equal((await get(base, '/pedidos/%31%30%30%31')).status, 200)
  }))
