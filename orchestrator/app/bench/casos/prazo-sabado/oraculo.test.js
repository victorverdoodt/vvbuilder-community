import { test } from 'node:test'
import assert from 'node:assert/strict'
import { get, withServer } from './apoio.js'

test('caso: sábado e domingo não contam', () =>
  withServer(async (base) => {
    const prazo = async (data, dias) => (await (await get(base, `/entrega/prazo?data=${data}&dias=${dias}`)).json()).data
    assert.equal(await prazo('2026-10-30', 1), '2026-11-02')
    assert.equal(await prazo('2026-10-31', 1), '2026-11-02')
    assert.equal(await prazo('2026-10-26', 10), '2026-11-09')
  }))
