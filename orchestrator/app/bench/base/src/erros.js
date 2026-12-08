/** Erro de entrada do cliente: vira 400 (ou o status informado) com { erro }. */
export class ErroDeValidacao extends Error {
  constructor(mensagem, status = 400) {
    super(mensagem)
    this.status = status
  }
}
