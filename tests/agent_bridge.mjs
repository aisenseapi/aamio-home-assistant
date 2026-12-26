// Offline only. The private pipes carry HTTP requests and responses for FakeAamio.
import { createInterface } from 'node:readline';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const load = (...path) => import(pathToFileURL(join(...path)).href);
const nodeRed = process.env.AAMIO_NODE_RED;
const { Keys, Aamio, sha256hex } = await load(nodeRed, 'vendor/aamio.js');
const { fixture } = await load(nodeRed, 'test/fixture.mjs');
const { createResponder } = await load(nodeRed, 'lib/agent.mjs');
const { session } = await load(nodeRed, 'lib/session.mjs');

globalThis.fetch = async () => { throw Error('No network'); };
const {fetchFn, service, requests} = fixture();
const shutdown = new AbortController();
const listeners = [];
const rounds = [];
const custom = process.argv[2] === 'custom';
const addresses = {};
let replies = 0;
let failed = false;
const markFailed = () => { failed = true; };
const emit = value => process.stdout.write(JSON.stringify(value) + '\n');

// These two deterministic workers stand in for local automations, not LLMs.
function runRule(role, prompt) {
  const [instruction, quoted] = prompt.split('\n');
  const {task, draft, review} = JSON.parse(quoted);
  const [needed, available] = task.match(/\d+/g).map(Number);
  if (role === 'writer' && instruction.startsWith('Draft') && !draft && !review) {
    rounds.push('draft');
    return 'The workshop has ' + available + ' lamps.';
  }
  if (role === 'reviewer' && instruction.startsWith('Check') && draft?.includes(available+' lamps') && !review) {
    rounds.push('review');
    return 'Mention that ' + (needed - available) + ' lamps are missing.';
  }
  if (role === 'writer' && instruction.startsWith('Correct') && draft?.includes(available+' lamps') &&
      review?.includes((needed - available)+' lamps are missing')) {
    rounds.push('revision');
    return draft + ' We need ' + review.match(/\d+/)[0] + ' more for the workshop.';
  }
  throw Error('Unexpected handoff');
}

async function start(role) {
  // Public test vectors, derived again inside the Python test. No saved credentials.
  const agent = Keys.fromSeedHex(sha256hex('sample-node-red-'+role));
  const caller = Keys.fromSeedHex(sha256hex('sample-home-assistant-'+role));
  const io = session({
    seed: Buffer.from(agent.seed).toString('hex'), publicKey:caller.public,
    fetchFn, signal:shutdown.signal,
  });
  const ready = Promise.withResolvers();
  const responder = createResponder({
    io, seconds:120,
    node:{
      status() {}, error:markFailed, warn:markFailed,
      send([msg,ack,box]) {
        if (box) ready.resolve(box.writeAddress);
        if (ack?.aamio?.status === 'replied') replies++;
        if (!msg) return;
        try {
          if (!msg.aamio.verified || msg.aamio.status !== 'task') throw Error();
          const result = runRule(role,msg.payload);
          responder.reply({...msg,payload:result}).catch(markFailed);
        } catch { markFailed(); }
      },
    },
  });
  listeners.push(responder.listen().catch(markFailed));
  const address = await ready.promise;
  if (custom) {
    addresses[role] = address;
    return;
  }
  // Fake presence is confined to this process and lets HA test Auto by key.
  const peer = new Aamio({keys:agent,fetch:fetchFn});
  await peer.presence.publish({w:address,ttl:60});
}

try {
  await Promise.all([start('writer'),start('reviewer')]);
  for await (const line of createInterface({input:process.stdin})) {
    const {method,path,headers,body,stop} = JSON.parse(line);
    if (stop) break;
    if (custom && method === 'fixture') { emit(addresses); continue; }
    if (custom && path.startsWith('p/')) throw Error('Custom must not look up a key');
    if (failed) throw Error();
    const response = await fetchFn('https://aamio.at/'+path,{method,headers,body});
    emit({status:response.status,data:await response.json()});
  }
} catch { markFailed(); }
finally {
  shutdown.abort();
  await Promise.all(listeners);
  const posts = requests.filter(r=>r.method === 'POST' && !r.path.startsWith('p/'));
  const encrypted = posts.filter(r => {
    try { return JSON.parse(r.body).e2ee === 'nacl.box.v1' && !r.body.includes('lamps'); }
    catch { return false; }
  });
  emit({failed, rounds, replies, posts:posts.length, sealed:encrypted.length, open:service.threads.size});
}
