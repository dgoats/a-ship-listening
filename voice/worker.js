// Turns text into speech inside the browser, so that any ship's name can be said.
// Send it { id, text }; it answers { id, samples, sampleRate } or { id, error }.
// The voice is Piper's "kristin", which was made from public domain LibriVox recordings.
import * as ort from "./ort.wasm.min.mjs";
import { phonemize } from "./phonemizer.js";

const PACE = 1.1;               // above 1 is slower

ort.env.wasm.numThreads = 1;
ort.env.wasm.wasmPaths = new URL("./", import.meta.url).href;

async function load(file) {
  const reply = await fetch(new URL(file, import.meta.url));
  if (!reply.ok) throw new Error(`${file}: ${reply.status}`);
  return reply;
}

const ready = (async () => {
  const [config, model] = await Promise.all([
    load("kristin.json").then(reply => reply.json()),
    load("kristin.onnx").then(reply => reply.arrayBuffer()),
  ]);
  return { ...config, session: await ort.InferenceSession.create(new Uint8Array(model)) };
})();
ready.then(() => postMessage({ ready: true }), error => postMessage({ failed: String(error) }));

// The phonemizer drops punctuation, which is what makes the voice pause, so it is put back.
async function phonemes(text) {
  let result = "";
  for (const [, words, mark] of text.matchAll(/([^,.:;!?]+)([,.:;!?]?)/g)) {
    if (!words.trim()) continue;
    result += (result && " ") + (await phonemize(words.trim(), "en-us")).join(" ") + mark;
  }
  return result.normalize("NFD");
}

async function speak(text) {
  const { ids, sampleRate, session } = await ready;
  const input = [...ids["^"], ...ids["_"]];
  for (const sound of await phonemes(text)) if (ids[sound]) input.push(...ids[sound], ...ids["_"]);
  input.push(...ids["$"]);
  const result = await session.run({
    input: new ort.Tensor("int64", BigInt64Array.from(input, BigInt), [1, input.length]),
    input_lengths: new ort.Tensor("int64", BigInt64Array.of(BigInt(input.length)), [1]),
    scales: new ort.Tensor("float32", Float32Array.of(0.667, PACE, 0.8), [3]),
  });
  return { samples: result[session.outputNames[0]].data.slice(), sampleRate };
}

let last = Promise.resolve();   // one at a time
onmessage = ({ data: { id, text } }) => {
  last = last.then(async () => {
    try {
      const { samples, sampleRate } = await speak(text);
      postMessage({ id, samples, sampleRate }, [samples.buffer]);
    } catch (error) {
      postMessage({ id, error: String(error) });
    }
  });
};
