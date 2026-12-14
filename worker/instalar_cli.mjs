// Instala a CLI de agente de um kit (kits/cli-* aqui, ou o kit de um plugin do VVPost): o kit.json é a única fonte do
// pacote e da versão. Vai na imagem do worker em /opt/vvbuilder/instalar_cli.mjs, para o Dockerfile de um kit de CLI ser
// só isto:
//   COPY kit.json /tmp/kit/kit.json
//   RUN node /opt/vvbuilder/instalar_cli.mjs /tmp/kit
// Para cada pasta: npm install -g <instalar.npm>@<instalar.versao>, tira o que instalar.limpar lista (caminhos dentro do
// pacote instalado), confere "<binario> --version" de cada CLI do manifesto e copia o kit.json para
// /opt/vvbuilder-kits/<id>/, onde o worker acha as CLIs (worker/vvbuilder_worker/clis.py).
import { execFileSync } from 'node:child_process'
import { cpSync, globSync, mkdirSync, readFileSync, rmSync } from 'node:fs'
import { join } from 'node:path'

const PACOTE = /^(@[a-z0-9][a-z0-9._-]*\/)?[a-z0-9][a-z0-9._-]*$/
const VERSAO = /^[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}$/
const ID = /^[a-z0-9][a-z0-9-]{0,39}$/
const npm = (...args) => execFileSync('npm', args, { stdio: 'inherit' })
const raiz = execFileSync('npm', ['root', '-g']).toString().trim()
const pastas = process.argv.slice(2)
for (const pasta of pastas) {
  const kit = JSON.parse(readFileSync(join(pasta, 'kit.json'), 'utf8'))
  const { npm: pacote, versao = 'latest', limpar = [] } = kit.instalar || {}
  if (!ID.test(String(kit.id || ''))) throw new Error(`${pasta}: id inválido no kit.json`)
  if (!PACOTE.test(String(pacote || ''))) throw new Error(`${kit.id}: "instalar.npm" não é um nome de pacote npm`)
  if (!VERSAO.test(String(versao))) throw new Error(`${kit.id}: "instalar.versao" inválida`)
  npm('install', '-g', '--no-audit', '--no-fund', `${pacote}@${versao}`)
  for (const padrao of limpar) {
    if (String(padrao).includes('..')) throw new Error(`${kit.id}: "instalar.limpar" fica dentro do pacote`)
    for (const caminho of globSync(join(raiz, pacote, padrao))) rmSync(caminho, { recursive: true, force: true })
  }
  for (const cli of Object.values(kit.clis || {})) if (cli.binario) execFileSync(cli.binario, ['--version'], { stdio: 'inherit' })
  mkdirSync(`/opt/vvbuilder-kits/${kit.id}`, { recursive: true })
  cpSync(join(pasta, 'kit.json'), `/opt/vvbuilder-kits/${kit.id}/kit.json`)
  console.log(`kit ${kit.id}: ${pacote}@${versao}`)
}
if (pastas.length) npm('cache', 'clean', '--force')
