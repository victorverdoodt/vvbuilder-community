import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { createHandler } from '../src/app.js'

async function withServer(fn) {
  const server = createServer(createHandler({ token: 't' }))
  await new Promise((r) => server.listen(0, '127.0.0.1', r))
  const base = `http://127.0.0.1:${server.address().port}`
  try {
    await fn(base)
  } finally {
    server.close()
  }
}

const auth = { Authorization: 'Bearer t' }
const get = (base, path) => fetch(`${base}${path}`, { headers: auth })
const post = (base, path, body) => fetch(`${base}${path}`, { method: 'POST', headers: { ...auth, 'Content-Type': 'application/json' }, body: JSON.stringify(body) })

test('health responde ok', () =>
  withServer(async (base) => {
    assert.equal((await fetch(`${base}/health`)).status, 200)
  }))

test('pedidos exige token', () =>
  withServer(async (base) => {
    assert.equal((await fetch(`${base}/pedidos`)).status, 401)
  }))

test('lista os pedidos', () =>
  withServer(async (base) => {
    const res = await get(base, '/pedidos')
    assert.equal(res.status, 200)
    const body = await res.json()
    assert.equal(body.itens.length, 7)
    assert.equal(body.total, 7)
  }))

test('busca um pedido pelo id', () =>
  withServer(async (base) => {
    const res = await get(base, '/pedidos/1001')
    assert.equal(res.status, 200)
    assert.equal((await res.json()).cliente, 'Ana')
    assert.equal((await get(base, '/pedidos/9999')).status, 404)
  }))

test('total do carrinho com frete', () =>
  withServer(async (base) => {
    const res = await post(base, '/carrinho/total', { itens: [{ produto: 'P1', quantidade: 2 }] })
    assert.equal(res.status, 200)
    assert.deepEqual(await res.json(), { subtotal: 25.8, desconto: 0, frete: 15, total: 40.8 })
  }))

test('cria um pedido e baixa o estoque', () =>
  withServer(async (base) => {
    const res = await post(base, '/pedidos', { cliente: 'Hugo', itens: [{ produto: 'P1', quantidade: 1 }] })
    assert.equal(res.status, 201)
    assert.equal((await res.json()).status, 'pendente')
    const produtos = (await (await get(base, '/produtos')).json()).itens
    assert.equal(produtos.find((p) => p.id === 'P1').estoque, 9)
  }))

test('prazo de entrega em dias úteis', () =>
  withServer(async (base) => {
    // segunda-feira + 1 dia útil = terça-feira
    const res = await get(base, '/entrega/prazo?data=2026-10-26&dias=1')
    assert.equal(res.status, 200)
    assert.equal((await res.json()).data, '2026-10-27')
  }))
