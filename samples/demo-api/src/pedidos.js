// Dados em memória: o suficiente para a demonstração.
export const pedidos = [
  { id: '1001', cliente: 'Ana', total: 150.5, status: 'pago' },
  { id: '1002', cliente: 'Bruno', total: 89.9, status: 'pendente' },
  { id: '1003', cliente: 'Carla', total: 230, status: 'enviado' }
]

export function listarPedidos() {
  return pedidos
}
