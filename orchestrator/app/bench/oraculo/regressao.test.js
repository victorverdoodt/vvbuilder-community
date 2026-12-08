// Regressão: o comportamento de toda a API, que nenhuma correção pode quebrar. Roda junto do teste de cada caso.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { auth, get, post, total, withServer } from './apoio.js'

test('regressão: autenticação em todas as rotas fora do /health', () =>
  withServer(async (base) => {
    assert.equal((await fetch(`${base}/health`)).status, 200)
    for (const path of ['/pedidos', '/pedidos/1001', '/produtos', '/entrega/prazo?data=2026-10-26&dias=1']) {
      assert.equal((await fetch(`${base}${path}`)).status, 401, path)
      assert.equal((await get(base, path, { Authorization: 'Bearer errado' })).status, 401, path)
    }
    assert.equal((await fetch(`${base}/carrinho/total`, { method: 'POST', body: '{}' })).status, 401)
  }))

test('regressão: listagem, filtro e paginação', () =>
  withServer(async (base) => {
    const todos = await (await get(base, '/pedidos')).json()
    assert.equal(todos.itens.length, 7)
    assert.equal(todos.paginas, 1)
    const pagos = await (await get(base, '/pedidos?status=pago')).json()
    assert.deepEqual(pagos.itens.map((p) => p.id), ['1001', '1004', '1006'])
    const p2 = await (await get(base, '/pedidos?tamanho=3&pagina=2')).json()
    assert.deepEqual(p2.itens.map((p) => p.id), ['1004', '1005', '1006'])
    assert.equal(p2.paginas, 3)
    assert.equal((await get(base, '/pedidos?status=cancelado')).status, 400)
    assert.equal((await get(base, '/pedidos?tamanho=0')).status, 400)
  }))

test('regressão: busca por id', () =>
  withServer(async (base) => {
    assert.equal((await (await get(base, '/pedidos/1003')).json()).cliente, 'Carla')
    assert.equal((await get(base, '/pedidos/9999')).status, 404)
  }))

test('regressão: carrinho', () =>
  withServer(async (base) => {
    assert.deepEqual(await total(base, [{ produto: 'P1', quantidade: 2 }]), { subtotal: 25.8, desconto: 0, frete: 15, total: 40.8 })
    assert.deepEqual(await total(base, [{ produto: 'P3', quantidade: 2 }]), { subtotal: 299.8, desconto: 0, frete: 0, total: 299.8 })
    assert.deepEqual(await total(base, [{ produto: 'P4', quantidade: 2 }], 'menos20'), { subtotal: 100, desconto: 20, frete: 15, total: 95 })
    for (const itens of [[], [{ produto: 'X', quantidade: 1 }], [{ produto: 'P1', quantidade: 0 }], [{ produto: 'P1', quantidade: 1.5 }]]) {
      assert.equal((await post(base, '/carrinho/total', { itens })).status, 400, JSON.stringify(itens))
    }
    assert.equal((await post(base, '/carrinho/total', { itens: [{ produto: 'P1', quantidade: 1 }], cupom: 'NAOEXISTE' })).status, 400)
  }))

test('regressão: pedido novo', () =>
  withServer(async (base) => {
    const res = await post(base, '/pedidos', { cliente: 'Hugo', itens: [{ produto: 'P2', quantidade: 3 }, { produto: 'P4', quantidade: 1 }] })
    assert.equal(res.status, 201)
    const pedido = await res.json()
    assert.equal(pedido.id, '1008')
    assert.equal(pedido.total, 71.9)
    assert.equal((await (await get(base, '/pedidos/1008')).json()).cliente, 'Hugo')
    const produtos = (await (await get(base, '/produtos')).json()).itens
    assert.equal(produtos.find((p) => p.id === 'P2').estoque, 97)
    assert.equal(produtos.find((p) => p.id === 'P4').estoque, 7)
    assert.equal((await post(base, '/pedidos', { cliente: '', itens: [{ produto: 'P2', quantidade: 1 }] })).status, 400)
    assert.equal((await post(base, '/pedidos', { cliente: 'Iara', itens: [{ produto: 'P3', quantidade: 3 }] })).status, 422)
  }))

test('regressão: prazo de entrega', () =>
  withServer(async (base) => {
    const prazo = async (data, dias) => (await (await get(base, `/entrega/prazo?data=${data}&dias=${dias}`)).json()).data
    assert.equal(await prazo('2026-10-26', 3), '2026-10-29')
    assert.equal(await prazo('2026-10-26', 0), '2026-10-26')
    assert.equal(await prazo('2026-10-28', 5), '2026-11-04')
    assert.equal((await get(base, '/entrega/prazo?data=ontem&dias=1')).status, 400)
  }))
