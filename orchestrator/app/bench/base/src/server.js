import { createServer } from 'node:http'
import { createHandler } from './app.js'

const port = Number(process.env.PORT ?? 3000)
const host = process.env.HOST ?? '0.0.0.0'
const token = process.env.API_TOKEN
if (!token) {
  console.error('Defina API_TOKEN.')
  process.exit(1)
}

const handler = createHandler({ token })
const logged = (req, res) => {
  const started = process.hrtime.bigint()
  res.on('finish', () => console.log(`${new Date().toISOString()} ${req.method} ${req.url} ${res.statusCode} ${Number(process.hrtime.bigint() - started) / 1e6} ms`))
  handler(req, res)
}

createServer(logged).listen(port, host, () => console.log(`loja-api em http://${host}:${port}`))
