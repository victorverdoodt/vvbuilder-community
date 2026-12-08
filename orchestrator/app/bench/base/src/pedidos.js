import { calcularTotal } from './carrinho.js'
import { ErroDeValidacao } from './erros.js'

const STATUS = ['pago', 'pendente', 'enviado']

/** Lista paginada. status: filtro opcional (sem diferença entre maiúsculas e minúsculas). pagina começa em 1. */
export function listarPedidos(dados, { status, pagina = 1, tamanho = 20 } = {}) {
  let itens = dados.pedidos
  if (status) {
    const s = String(status).toLowerCase()
    if (!STATUS.includes(s)) throw new ErroDeValidacao(`status inválido: ${status}`)
    itens = itens.filter((p) => p.status === s)
  }
  if (!Number.isInteger(pagina) || pagina < 1) throw new ErroDeValidacao('pagina inválida')
  if (!Number.isInteger(tamanho) || tamanho < 1 || tamanho > 100) throw new ErroDeValidacao('tamanho inválido (1 a 100)')
  const inicio = (pagina - 1) * tamanho
  return { itens: itens.slice(inicio, inicio + tamanho), total: itens.length, pagina, tamanho, paginas: Math.ceil(itens.length / tamanho) }
}

export function buscarPedido(dados, id) {
  return dados.pedidos.find((p) => p.id === id) ?? null
}

/**
 * Cria o pedido e baixa o estoque. Sem estoque para algum item, nada muda e o erro é 422.
 */
export function criarPedido(dados, { cliente, itens, cupom } = {}) {
  if (typeof cliente !== 'string' || !cliente.trim()) throw new ErroDeValidacao('cliente é obrigatório')
  const conta = calcularTotal(dados, itens, cupom)
  // A quantidade de cada produto no pedido inteiro: o mesmo produto pode vir em mais de uma linha.
  const quantidades = new Map()
  for (const item of itens) quantidades.set(item.produto, (quantidades.get(item.produto) ?? 0) + item.quantidade)
  for (const [id, quantidade] of quantidades) {
    const produto = dados.produtos.find((p) => p.id === id)
    if (produto.estoque < quantidade) throw new ErroDeValidacao(`estoque insuficiente para ${id}`, 422)
  }
  for (const [id, quantidade] of quantidades) {
    dados.produtos.find((p) => p.id === id).estoque -= quantidade
  }
  const pedido = { id: String(1001 + dados.pedidos.length), cliente: cliente.trim(), status: 'pendente', ...conta, itens }
  dados.pedidos.push(pedido)
  return pedido
}
