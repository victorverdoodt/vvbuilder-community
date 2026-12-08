import { ErroDeValidacao } from './erros.js'

export const FRETE = 15
// Frete grátis em compras a partir deste valor (subtotal dos produtos, antes do desconto).
export const FRETE_GRATIS_A_PARTIR_DE = 200

const centavos = (valor) => Math.round(valor * 100) / 100

/**
 * Total do carrinho. itens: [{ produto, quantidade }]; cupom: código opcional (maiúsculas ou minúsculas).
 * O desconto do cupom vale sobre os produtos; o frete nunca tem desconto.
 */
export function calcularTotal(dados, itens, codigoCupom) {
  if (!Array.isArray(itens) || itens.length === 0) throw new ErroDeValidacao('o carrinho está vazio')
  let subtotal = 0
  for (const item of itens) {
    const produto = dados.produtos.find((p) => p.id === item?.produto)
    if (!produto) throw new ErroDeValidacao(`produto ${item?.produto} não existe`)
    if (!Number.isInteger(item.quantidade) || item.quantidade < 1) throw new ErroDeValidacao(`quantidade inválida para ${produto.id}`)
    subtotal += produto.preco * item.quantidade
  }
  subtotal = centavos(subtotal)

  let desconto = 0
  if (codigoCupom) {
    const cupom = dados.cupons[String(codigoCupom).toUpperCase()]
    if (!cupom) throw new ErroDeValidacao('cupom inválido')
    desconto = cupom.tipo === 'percentual' ? centavos((subtotal * cupom.valor) / 100) : Math.min(cupom.valor, subtotal)
  }

  const frete = subtotal >= FRETE_GRATIS_A_PARTIR_DE ? 0 : FRETE
  return { subtotal, desconto, frete, total: centavos(subtotal - desconto + frete) }
}
