// Instala a CLI de agente de um kit (kits/cli-* aqui, ou o kit de um plugin do VVPost): o kit.json é a única fonte do
// pacote e da versão. Vai na imagem do worker em /opt/vvbuilder/instalar_cli.mjs, para o Dockerfile de um kit de CLI ser
// só isto:
//   COPY kit.json /tmp/kit/kit.json
//   RUN node /opt/vvbuilder/instalar_cli.mjs /tmp/kit
// Kit de script ("instalar": {"script": "arquivo.py"}): o arquivo da pasta do kit vira /usr/local/bin/<binario>, sem npm.
// Para cada pasta: npm install -g <instalar.npm>@<instalar.versao>, tira o que instalar.limpar lista (caminhos dentro do
// pacote instalado), confere "<binario> --version" de cada CLI do manifesto e copia o kit.json para
// /opt/vvbuilder-kits/<id>/, onde o worker acha as CLIs (worker/vvbuilder_worker/clis.py).
import { execFileSync } from 'node:child_process'
import { chmodSync, cpSync, globSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

const PACOTE = /^(@[a-z0-9][a-z0-9._-]*\/)?[a-z0-9][a-z0-9._-]*$/
const VERSAO = /^[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}$/
const ID = /^[a-z0-9][a-z0-9-]{0,39}$/
const SCRIPT = /^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$/
const npm = (...args) => execFileSync('npm', args, { stdio: 'inherit' })
const raiz = execFileSync('npm', ['root', '-g']).toString().trim()
const pastas = process.argv.slice(2)
for (const pasta of pastas) {
  const kit = JSON.parse(readFileSync(join(pasta, 'kit.json'), 'utf8'))
  const { npm: pacote, script, versao = 'latest', limpar = [] } = kit.instalar || {}
  if (!ID.test(String(kit.id || ''))) throw new Error(`${pasta}: id inválido no kit.json`)
  if (script !== undefined) {
    // Kit de script (o relay do ChatGPT): o arquivo da pasta do kit vira o binário de cada CLI, sem npm.
    if (!SCRIPT.test(String(script))) throw new Error(`${kit.id}: "instalar.script" é um arquivo da pasta do kit`)
    const codigo = readFileSync(join(pasta, script), 'utf8').replace(/\r\n/g, '\n')
    for (const cli of Object.values(kit.clis || {})) {
      if (!SCRIPT.test(String(cli.binario || ''))) throw new Error(`${kit.id}: "binario" inválido`)
      writeFileSync(`/usr/local/bin/${cli.binario}`, codigo)
      chmodSync(`/usr/local/bin/${cli.binario}`, 0o755)
    }
  } else {
    if (!PACOTE.test(String(pacote || ''))) throw new Error(`${kit.id}: "instalar.npm" não é um nome de pacote npm`)
    if (!VERSAO.test(String(versao))) throw new Error(`${kit.id}: "instalar.versao" inválida`)
    npm('install', '-g', '--no-audit', '--no-fund', `${pacote}@${versao}`)
    for (const padrao of limpar) {
      if (String(padrao).includes('..')) throw new Error(`${kit.id}: "instalar.limpar" fica dentro do pacote`)
      for (const caminho of globSync(join(raiz, pacote, padrao))) rmSync(caminho, { recursive: true, force: true })
    }
  }
  for (const cli of Object.values(kit.clis || {})) if (cli.binario) execFileSync(cli.binario, ['--version'], { stdio: 'inherit' })
  mkdirSync(`/opt/vvbuilder-kits/${kit.id}`, { recursive: true })
  cpSync(join(pasta, 'kit.json'), `/opt/vvbuilder-kits/${kit.id}/kit.json`)
  console.log(`kit ${kit.id}: ${script ? `script ${script}` : `${pacote}@${versao}`}`)
}
if (pastas.length) npm('cache', 'clean', '--force')
