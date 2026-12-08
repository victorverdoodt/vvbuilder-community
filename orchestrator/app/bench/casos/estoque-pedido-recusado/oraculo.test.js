import { test } from 'node:test'
import assert from 'node:assert/strict'
import { get, post, withServer } from './apoio.js'

test('caso: pedido recusado não muda o estoque', () =>
  withServer(async (base) => {
    const res = await post(base, '/pedidos', { cliente: 'Hugo', itens: [{ produto: 'P1', quantidade: 2 }, { produto: 'P3', quantidade: 5 }] })
    assert.equal(res.status, 422)
    const estoque = async () => Object.fromEntries((await (await get(base, '/produtos')).json()).itens.map((p) => [p.id, p.estoque]))
    assert.deepEqual(await estoque(), { P1: 10, P2: 100, P3: 2, P4: 8, P5: 50 })
    assert.equal((await (await get(base, '/pedidos')).json()).total, 7)
    const mesmo = await post(base, '/pedidos', { cliente: 'Iara', itens: [{ produto: 'P3', quantidade: 1 }, { produto: 'P3', quantidade: 2 }] })
    assert.equal(mesmo.status, 422, 'o mesmo produto em duas linhas soma a quantidade')
    assert.equal((await estoque()).P3, 2)
  }))
