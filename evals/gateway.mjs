// Calls the gateway and returns one line to assert on: "200 <reply text>" or "400 prompt_injection".
// Promptfoo's own HTTP provider treats every 429 as a failed run, but a refused budget is a result here.
export default class Gateway {
  id() {
    return 'gateway';
  }

  async callApi(prompt, { vars }) {
    const response = await fetch(`${process.env.GATEWAY_URL}/v1/chat/completions`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${vars.broke ? process.env.EVAL_BROKE_KEY : process.env.EVAL_KEY}`,
      },
      body: JSON.stringify({ model: vars.model, max_tokens: 1000, messages: [{ role: 'user', content: prompt }] }),
      signal: AbortSignal.timeout(70_000),
    });
    const json = await response.json();
    return { output: `${response.status} ${json.error ? json.error.code : json.choices[0].message.content}` };
  }
}
