// Offline protocol fixture. Only the subprocess's private stdio pipes are used.
import { createInterface } from 'node:readline';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const load = (...path) => import(pathToFileURL(join(...path)).href);
const nodeRed = process.env.AAMIO_NODE_RED;
const browser = process.env.AAMIO_BROWSER;
const { fixture, partner } = await load(nodeRed, 'test/fixture.mjs');
const { session } = await load(nodeRed, 'lib/session.mjs');
const readers = [];
if (browser) for (const name of ['chrome','firefox']) readers.push((await load(browser, name, 'decision.js')).decisionOf);
// A message with this ending gets a YES and a NO button in the aamio extension.
const ending = /\n\nReply ([A-Z2-7]{6}) YES or \1 NO within ([1-9]\d{1,2}) seconds\.$/;

globalThis.fetch = async () => { throw Error('Network disabled'); };
const send = data => process.stdout.write(JSON.stringify(data) + '\n');
const f = fixture();
const inbox = await partner(f);
const reply = session({ seed: Buffer.from(f.b.seed).toString('hex'), publicKey:f.a.public, fetchFn:f.fetchFn });
send({seed: f.contact.credentials.seed, person:f.b.public, address:inbox.w});

async function handle({method, path, headers, body, choice}) {
  const res = await f.fetchFn('https://aamio.at/'+path, {method, headers, body});
  const data = await res.json();
  if (method === 'POST' && path === inbox.w) {
    const msg = (await f.peer.read(inbox)).messages.at(-1);
    if (!msg?.checked || !msg.encrypted || !msg.verified || msg.json.app !== 'Home Assistant') {
      throw Error('Failed to authenticate or read sender');
    }
    const {text,reply_to:w} = msg.json;
    const d = ending.exec(text);
    for (const decisionOf of readers) {
      const found = decisionOf(msg, msg.at);
      if (Boolean(found) !== Boolean(d) || (found && found.w !== w)) throw Error('Browser did not recognise the question');
    }
    if (w) {
      const tag = w.slice(0,6).toUpperCase();
      if (choice === 'text') {
        if (d || !text.endsWith('Start your reply with '+tag+' followed by a space and your answer within 10 seconds.')) throw Error();
        await reply.send(w,{text:tag+' YES'});
      } else {
        if (!d || d[1] !== tag) throw Error('The question has no buttons');
        for (const value of ['BAD XX', tag+' YES!!', tag+' '+choice]) await reply.send(w, {text:value});
      }
    } else if (text !== 'Sealed example') throw Error();
  }
  return {status:res.status,data};
}
for await (const line of createInterface({input:process.stdin})) {
  try { send(await handle(JSON.parse(line))); }
  catch { send({error:true}); }
}
