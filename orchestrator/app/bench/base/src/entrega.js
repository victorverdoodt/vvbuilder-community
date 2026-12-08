import { ErroDeValidacao } from './erros.js'

/**
 * Data prevista de entrega: a data do pedido mais `dias` dias úteis (segunda a sexta; feriados não entram).
 * Datas em AAAA-MM-DD, sem fuso.
 */
export function prazoDeEntrega(data, dias) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(data)) || Number.isNaN(Date.parse(`${data}T00:00:00Z`))) throw new ErroDeValidacao('data inválida (AAAA-MM-DD)')
  if (!Number.isInteger(dias) || dias < 0 || dias > 60) throw new ErroDeValidacao('dias inválido (0 a 60)')
  const d = new Date(`${data}T00:00:00Z`)
  let contados = 0
  while (contados < dias) {
    d.setUTCDate(d.getUTCDate() + 1)
    const semana = d.getUTCDay()
    if (semana !== 0 && semana !== 6) contados++
  }
  return d.toISOString().slice(0, 10)
}
