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

const auth = { headers: { Authorization: 'Bearer t' } }

test('health responde ok', () =>
  withServer(async (base) => {
    const res = await fetch(`${base}/health`)
    assert.equal(res.status, 200)
  }))

test('pedidos exige token', () =>
  withServer(async (base) => {
    assert.equal((await fetch(`${base}/pedidos`)).status, 401)
  }))

test('lista os pedidos', () =>
  withServer(async (base) => {
    const res = await fetch(`${base}/pedidos`, auth)
    assert.equal(res.status, 200)
    assert.equal((await res.json()).itens.length, 3)
  }))
