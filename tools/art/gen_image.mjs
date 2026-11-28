#!/usr/bin/env node
// Generates one image with nanobanana.io (Nano Banana models) and saves it.
// The API key comes from the NANOBANANA_API_KEY environment variable (loaded by the shell profile); it is never printed.
//
// Usage:
//   node tools/art/gen_image.mjs --prompt "..." --out art_source/raw/name.png [--model flash|pro] [--aspect 1:1] [--ref https://...]...
//
// API (same as the eoneom art pipeline): POST /create returns a task id, POST /check is polled until the task
// completes, then the result URL is downloaded. References must be public HTTPS URLs.
import { mkdir, writeFile } from 'node:fs/promises'
import { dirname } from 'node:path'

const BASE_URL = 'https://nanobanana.io/api/v1'
const MODELS = { pro: { id: 'nano-banana-pro', credits: 20 }, flash: { id: 'nano-banana-2-1', credits: 10 } }
const POLL_INTERVAL_MS = 5_000
const POLL_TIMEOUT_MS = 5 * 60_000

const parseArgs = (argv) => {
  const args = { model: 'flash', aspect: '1:1', refs: [] }
  for (let i = 0; i < argv.length; i++) {
    const flag = argv[i]
    const value = argv[i + 1]
    switch (flag) {
      case '--prompt': args.prompt = value; i++; break
      case '--out': args.out = value; i++; break
      case '--model': args.model = value; i++; break
      case '--aspect': args.aspect = value; i++; break
      case '--ref': args.refs.push(value); i++; break
      default: throw new Error(`unknown argument ${flag}`)
    }
  }
  if (!args.prompt || !args.out) throw new Error('--prompt and --out are required')
  if (!MODELS[args.model]) throw new Error('--model must be flash or pro')
  for (const ref of args.refs) {
    if (!ref.startsWith('https://')) throw new Error(`reference ${ref} must be a public https URL`)
  }
  return args
}

const apiKey = () => {
  const key = process.env.NANOBANANA_API_KEY
  if (!key) throw new Error('NANOBANANA_API_KEY is not set (load ~/.config/secrets/env from the shell profile)')
  return key
}

const call = async (endpoint, body) => {
  const response = await fetch(`${BASE_URL}/${endpoint}`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${apiKey()}`, 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  const text = await response.text()
  if (!response.ok) throw new Error(`nanobanana.io ${endpoint} answered ${response.status}: ${text.slice(0, 300)}`)
  return JSON.parse(text)
}

const main = async () => {
  const args = parseArgs(process.argv.slice(2))
  const model = MODELS[args.model]
  const input = { prompt: args.prompt, aspect_ratio: args.aspect, resolution: '1k' }
  if (args.refs.length > 0) input.images = args.refs
  const created = await call('create', { model: model.id, input })
  const taskId = created?.data?.task_id
  if (!taskId) throw new Error(`create returned no task_id: ${JSON.stringify(created).slice(0, 300)}`)
  console.log(`task ${taskId} (${model.id}, ${model.credits} credits)`)
  const deadline = Date.now() + POLL_TIMEOUT_MS
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, POLL_INTERVAL_MS))
    const { data } = await call('check', { task_id: taskId })
    if (data?.status === 'failed') throw new Error(`task ${taskId} failed: ${data.failed_reason ?? 'no reason given'}`)
    const url = data?.status === 'completed' ? data.data?.results?.[0] : undefined
    if (url) {
      const download = await fetch(url)
      if (!download.ok) throw new Error(`downloading the result answered ${download.status}`)
      await mkdir(dirname(args.out), { recursive: true })
      await writeFile(args.out, Buffer.from(await download.arrayBuffer()))
      console.log(`saved ${args.out}`)
      return
    }
  }
  throw new Error(`task ${taskId} still processing after ${POLL_TIMEOUT_MS / 60_000} min`)
}

main().catch((error) => {
  console.error(error instanceof Error ? error.message : String(error))
  process.exit(1)
})
