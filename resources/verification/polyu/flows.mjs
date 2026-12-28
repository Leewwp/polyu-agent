import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';
import { join } from 'node:path';
import { chromium } from 'playwright';

const base = process.env.VERIFY_BASE;
const password = process.env.VERIFY_PASSWORD;
const output = process.env.VERIFY_EVIDENCE;
assert.match(base, /^http:\/\/127\.0\.0\.1:\d+$/);

const slow = 'Fixture slow: what hours does the PolyU fixture campus library open?';
const next = 'Fixture next: what hours does the PolyU fixture campus library open?';
const englishReject = 'What is the capital of Australia?';
const chineseReject = '法国的首都是哪座城市';

async function request(path, options = {}) {
  const { peer = false, cookie, signal, body, form, ...rest } = options;
  return fetch(`${base}${peer ? '/peer' : ''}/api/ragent${path}`, {
    ...rest, body: form ?? (body ? JSON.stringify(body) : undefined),
    headers: {
      ...(cookie ? { Cookie: cookie } : {}),
      ...(body ? { 'Content-Type': 'application/json' } : {}),
      Origin: base,
    },
    redirect: 'error',
    signal: signal ?? AbortSignal.timeout(32_000),
  });
}

async function envelope(path, options) {
  const response = await request(path, options);
  assert.equal(response.status, 200, path);
  return response.json();
}

async function ok(path, options) {
  const result = await envelope(path, options);
  assert.equal(result.code, '0', `${path}: ${result.message ?? JSON.stringify(result)}`);
  return result.data;
}

async function rejected(path, options, expected) {
  const result = await envelope(path, options);
  assert.equal(result.success, false, path);
  assert.match(result.message, expected, path);
}

async function login(username, peer) {
  const response = await request('/auth/login', { method: 'POST', body: { username, password }, peer });
  assert.equal(response.status, 200, 'login HTTP status');
  const result = await response.json();
  assert.equal(result.code, '0', `login ${username}: ${result.message}`);
  const cookie = response.headers.getSetCookie().find(value => /HttpOnly/i.test(value));
  assert.ok(cookie, 'HttpOnly session cookie');
  return cookie.split(';')[0];
}

async function waitFor(probe, description, timeout = 15_000) {
  const deadline = performance.now() + timeout;
  let lastError;
  while (performance.now() < deadline) {
    try {
      const value = await probe();
      if (value) return value;
    } catch (error) {
      lastError = error;
    }
    await delay(200);
  }
  throw new Error(`timed out waiting for ${description}`, { cause: lastError });
}

async function ready() {
  for (const peer of [false, true]) {
    await waitFor(async () => {
      const cookie = await login('verify-user', peer);
      const metadata = await ok('/agent/v1/meta', { cookie, peer });
      return metadata.model;
    }, `authenticated engine on ${peer ? 'peer' : 'app'} JVM`, 60_000);
    console.log(`ready: ${peer ? 'peer' : 'app'}`);
  }
}

async function* stream(cookie, question, options = {}) {
  const { conversationId, peer } = options;
  const response = await request('/agent/v1/chat', {
    cookie, peer, method: 'POST', body: { question, conversationId },
  });
  assert.equal(response.status, 200, 'SSE HTTP status');
  assert.match(response.headers.get('content-type') ?? '', /text\/event-stream/);
  let buffer = '';
  for await (const chunk of response.body.pipeThrough(new TextDecoderStream())) {
    buffer += chunk;
    for (;;) {
      const separator = /\r?\n\r?\n/.exec(buffer);
      if (!separator) break;
      const frame = buffer.slice(0, separator.index);
      buffer = buffer.slice(separator.index + separator[0].length);
      const kind = /^event:\s*(\S+)$/m.exec(frame)?.[1];
      const data = frame.split(/\r?\n/).filter(line => line.startsWith('data:'))
        .map(line => line.slice(5).trimStart()).join('\n');
      if (kind) yield { kind, data: data === '[DONE]' ? data : JSON.parse(data) };
    }
  }
  assert.equal(buffer.trim(), '', 'SSE ended with an incomplete frame');
}

async function all(events) {
  const result = [];
  for await (const event of events) result.push(event);
  return result;
}

function terminal(events, expected) {
  assert.deepEqual(events.filter(event =>
    ['cancel', 'finish', 'error', 'done'].includes(event.kind)).map(event => event.kind), [expected, 'done']);
  assert.equal(events.at(-1).data, '[DONE]');
}

async function stop(cookie, taskId, peer) {
  return ok(`/agent/v1/stop?taskId=${encodeURIComponent(taskId)}`, { method: 'POST', cookie, peer });
}

async function api() {
  await rejected('/user/me', {}, /未登录/);
  const user = await login('verify-user', false);
  const admin = await login('verify-admin', true);
  assert.equal((await ok('/user/me', { cookie: user, peer: true })).role, 'user');
  assert.equal((await ok('/user/me', { cookie: admin })).role, 'admin');
  await rejected('/knowledge-base', { cookie: user }, /无权|权限/);
  console.log('login, shared session and role enforcement');

  for (const [question, expected] of [
    [englishReject, /general topic outside campus/], [chineseReject, /校园之外的开放话题/],
  ]) {
    const frames = await all(stream(user, question));
    assert.deepEqual(frames.map(event => event.kind), ['meta', 'message', 'finish', 'done']);
    assert.match(frames[1].data.delta, expected);
    const history = await ok(`/agent/v1/conversations/${frames[0].data.conversationId}/messages`, { cookie: user });
    assert.equal(history.length, 2);
    assert.equal(history[0].content, question);
    assert.match(history[1].content, expected);
  }
  console.log('deterministic Chinese and English refusal, exact SSE order and database-backed readback');

  const snapshot = await ok('/agent/share', {
    method: 'POST', body: { conversationId: '100111', scope: 'full' }, cookie: user,
  });
  const sharePath = `/public/share/agent/${snapshot.token}`;
  const published = await ok(sharePath);
  assert.equal(published.messages[1].content, 'The synthetic campus archive opens at noon.');
  const [source] = published.messages[1].sources;
  assert.equal(source.docName, 'Synthetic campus archive');
  assert.equal(source.excerpt, 'The fixture opens at noon.');
  assert.equal(source.index, 1);
  assert.doesNotMatch(JSON.stringify(published), /private fixture tool detail|userId|thinkingContent/);
  await ok(`/agent/share/${snapshot.token}`, { method: 'DELETE', cookie: user, peer: true });
  await rejected(sharePath, {}, /失效|无效|不存在|过期/);
  console.log('anonymous sharing, source projection and revocation on the other JVM');

  const file = '# Synthetic campus reference\nVerification runs with a fixture object.\n';
  const form = new FormData();
  form.set('sourceType', 'file');
  form.set('processMode', 'chunk');
  form.set('file', new Blob([file], { type: 'text/markdown' }), 'campus-fixture.md');
  const doc = await ok('/knowledge-base/100100/docs/upload', { method: 'POST', form, cookie: admin });
  assert.equal(doc.docName, 'campus-fixture.md');
  const object = await request(`/knowledge-base/docs/${doc.id}/file`, { cookie: admin, peer: false });
  assert.equal(object.status, 200);
  assert.equal(await object.text(), file);
  assert.equal(await ok(`/knowledge-base/docs/${doc.id}/preview`, { cookie: admin }), file);
  console.log('multipart upload, object bytes and markdown preview');

  const first = stream(user, slow + ' peer-barrier');
  const { value: meta } = await first.next();
  assert.equal(meta.kind, 'meta');
  const { conversationId, taskId } = meta.data;
  await waitFor(async () => (await fetch(`${base}/fixture-model/slow`)).status === 204, 'slow model request');
  await rejected(`/agent/v1/stop?taskId=${taskId}`, { method: 'POST', cookie: admin, peer: true }, /任务不存在或已结束/);
  const cancelStart = Date.now();
  await stop(user, taskId, true);
  await stop(user, taskId, true);
  const cancelledFrames = await all(first);
  terminal(cancelledFrames, 'cancel');
  assert(Date.now() - cancelStart < 8000, 'cross-instance stop must complete before the model barrier expires');
  assert.doesNotMatch(JSON.stringify(cancelledFrames), /Fixture slow final answer/);
  assert.equal(cancelledFrames.at(-2).data.messageStatus, 'INTERRUPTED');

  const second = stream(user, next + ' peer-barrier', { conversationId, peer: true });
  const { value: newMeta } = await second.next();
  assert.equal(newMeta.kind, 'meta');
  assert.notEqual(newMeta.data.taskId, taskId);
  assert.equal(newMeta.data.conversationId, conversationId);
  await waitFor(async () => (await fetch(`${base}/fixture-model/next`)).status === 204, 'new model request');
  await stop(user, taskId, false);
  const fixture = (name, method = 'GET') =>
    fetch(`${base}/fixture-model/${name}`, { method, signal: AbortSignal.timeout(4000) });
  assert.equal((await fixture('next-ended')).status, 404, 'replacement still active after stale stop');
  assert.equal((await fixture('slow-ended')).status, 404, 'old reply has not completed');
  assert.equal((await fixture('release-slow', 'POST')).status, 204);
  await waitFor(async () => (await fixture('slow-ended')).status === 204, 'old response attempted');
  assert.equal((await fixture('next-ended')).status, 404);
  assert.equal((await fixture('release-next', 'POST')).status, 204);
  const secondFrames = await all(second);
  terminal(secondFrames, 'finish');
  assert.equal(secondFrames.at(-2).data.messageStatus, 'NORMAL');
  const history = await ok(`/agent/v1/conversations/${conversationId}/messages`, { cookie: user });
  assert.equal(history.filter(message => message.role === 'user').length, 2);
  assert.doesNotMatch(JSON.stringify(history), /Fixture slow final answer/);
  assert.equal(history.filter(message => message.content?.includes('Fixture next final answer.')).length, 1);
  console.log('real Redis + two JVMs: other-user stop denied, peer stop + repeat, same-session reask survives late old task stop');
}

async function browser() {
  const browser = await chromium.launch();
  try {
    for (const [width, lang] of [[390, 'zh'], [1440, 'en']]) {
      const context = await browser.newContext({ viewport: { width, height: 920 } });
      await context.route('**/*', route => {
        const url = new URL(route.request().url());
        return url.origin === base ? route.continue() : route.abort();
      });
      await context.addInitScript(language => localStorage.setItem('polyu.feed.lang', language), lang);
      const page = await context.newPage();
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      try {
        await page.goto(`${base}/login`);
        await page.getByPlaceholder(/请输入用户名或邮箱|Enter username or email/).fill('verify-user');
        await page.getByPlaceholder(/请输入密码|Enter password/).fill(password);
        await page.locator('button[type=submit]').click();
        await page.waitForURL('**/chat');
        await page.getByRole('textbox', { name: /^(消息|Message)$/ }).waitFor();
        assert.equal(await page.locator('html').getAttribute('lang'), lang);
        await page.screenshot({ path: join(output, `browser-${width}-chat.png`) });

        const input = page.getByRole('textbox', { name: /^(消息|Message)$/ });
        const send = page.getByRole('button', { name: /^(发送|Send)$/ });
        const stopButton = page.getByRole('button', { name: /停止生成|Stop generating/ });
        await input.fill(slow);
        await send.click();
        const stopResponse = page.waitForResponse(response =>
          response.url().includes('/api/ragent/agent/v1/stop?taskId=') && response.request().method() === 'POST');
        await stopButton.click();
        assert.equal((await (await stopResponse).json()).code, '0', 'UI stop endpoint accepted task ID');
        await page.waitForURL(/\/chat\/[^/?#]+/);
        const conversationURL = page.url();
        await input.fill(next);
        await send.click();
        await page.getByText(/Fixture next final answer\./).waitFor({ timeout: 20_000 });
        assert.equal(page.url(), conversationURL);
        await page.reload();
        await page.getByText(/Fixture next final answer\./).waitFor({ timeout: 15_000 });
        assert.equal(page.url(), conversationURL);
        await page.getByText(slow, { exact: true }).waitFor();
        await page.getByText(next, { exact: true }).waitFor();
        assert.equal(await page.getByText(/Fixture slow final answer\./).count(), 0);
        await page.screenshot({ path: join(output, `browser-${width}-reload.png`) });
        assert.deepEqual(errors, []);
        console.log(`viewport ${width}, lang=${lang}: login, immediate stop, reask and browser refresh readback`);
      } catch (error) {
        await page.screenshot({ path: join(output, `browser-${width}-failure.png`) });
        throw error;
      } finally {
        await context.close();
      }
    }
  } finally {
    await browser.close();
  }
}

const commands = { ready, api, browser };
const command = commands[process.argv[2]];
assert.ok(command, 'unknown verification command');
await command();
