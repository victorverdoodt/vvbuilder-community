// Dados em memória. Cada handler (createHandler) recebe uma cópia nova: um teste não vê o que o outro mudou.
export function novosDados() {
  return {
    produtos: [
      { id: 'P1', nome: 'Caderno', preco: 12.9, estoque: 10 },
      { id: 'P2', nome: 'Caneta', preco: 2.3, estoque: 100 },
      { id: 'P3', nome: 'Mochila', preco: 149.9, estoque: 2 },
      { id: 'P4', nome: 'Garrafa', preco: 50, estoque: 8 },
      { id: 'P5', nome: 'Estojo', preco: 0.1, estoque: 50 }
    ],
    pedidos: [
      { id: '1001', cliente: 'Ana', status: 'pago', total: 40.8 },
      { id: '1002', cliente: 'Bruno', status: 'pendente', total: 89.9 },
      { id: '1003', cliente: 'Carla', status: 'enviado', total: 230 },
      { id: '1004', cliente: 'Davi', status: 'pago', total: 17.3 },
      { id: '1005', cliente: 'Elisa', status: 'pendente', total: 64.5 },
      { id: '1006', cliente: 'Fábio', status: 'pago', total: 115 },
      { id: '1007', cliente: 'Gabi', status: 'enviado', total: 22.4 }
    ],
    cupons: {
      DEZ: { tipo: 'percentual', valor: 10 },
      MENOS20: { tipo: 'fixo', valor: 20 }
    }
  }
}
