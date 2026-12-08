import { readFileSync } from 'node:fs'
import { createServer } from 'node:http'
import { createHandler } from './app.js'

const port = Number(process.env.PORT ?? 3000)
const host = process.env.HOST ?? '0.0.0.0'
// No VVCloud os segredos do ambiente chegam no JSON de VVCLOUD_CONFIG_FILE ({ version, data }).
const vvcloud = process.env.VVCLOUD_CONFIG_FILE ? JSON.parse(readFileSync(process.env.VVCLOUD_CONFIG_FILE, 'utf8')).data : {}
const token = process.env.API_TOKEN ?? vvcloud.API_TOKEN
if (!token) {
  console.error('Defina API_TOKEN.')
  process.exit(1)
}

const handler = createHandler({ token })
// Uma linha por requisição: é o log da aplicação que o VVBuilder mostra em cada rodada.
const logged = (req, res) => {
  const started = process.hrtime.bigint()
  res.on('finish', () => console.log(`${new Date().toISOString()} ${req.method} ${req.url} ${res.statusCode} ${Number(process.hrtime.bigint() - started) / 1e6} ms`))
  handler(req, res)
}

createServer(logged).listen(port, host, () => console.log(`demo-api em http://${host}:${port}`))
