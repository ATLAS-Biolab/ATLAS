#!/usr/bin/env node
'use strict';

// Feishu / Lark OpenAPI client for ATLAS protected egress.
// Reads placeholder FEISHU_ACCESS_TOKEN injected by the sandbox runner and sends
// Authorization: Bearer <placeholder> only to open.feishu.cn / open.larksuite.com.

const fs = require('node:fs');
const path = require('node:path');

const ALLOWED_HOSTS = new Set(['open.feishu.cn', 'open.larksuite.com']);
const ALLOWED_METHODS = new Set(['GET', 'POST', 'PUT', 'PATCH', 'DELETE']);
const DEFAULT_BASE_URL = 'https://open.feishu.cn';
const MAX_UPLOAD_BYTES = 20 * 1024 * 1024;

function fail(code, msg, extra) {
  const payload = Object.assign({ code, msg }, extra || {});
  process.stderr.write(JSON.stringify(payload) + '\n');
  process.exit(1);
}

function resolveBaseUrl() {
  const raw = (process.env.FEISHU_BASE_URL || DEFAULT_BASE_URL).trim().replace(/\/+$/, '');
  let parsed;
  try {
    parsed = new URL(raw);
  } catch {
    fail(-100, 'invalid FEISHU_BASE_URL');
  }
  if (parsed.protocol !== 'https:' || !ALLOWED_HOSTS.has(parsed.hostname.toLowerCase())) {
    fail(-100, 'FEISHU_BASE_URL must be https://open.feishu.cn or https://open.larksuite.com');
  }
  return parsed.origin;
}

function normalizeApiPath(rawPath) {
  const trimmed = String(rawPath || '').trim();
  if (!trimmed || trimmed.includes('://') || trimmed.includes('..') || /\s/.test(trimmed)) {
    fail(-100, 'apiPath must be a relative OpenAPI path such as drive/v1/files');
  }
  const clean = trimmed.replace(/^\/+/, '');
  return clean.startsWith('open-apis/') ? `/${clean}` : `/open-apis/${clean}`;
}

function requireToken() {
  const token = (process.env.FEISHU_ACCESS_TOKEN || '').trim();
  if (!token) {
    fail(
      -100,
      'missing FEISHU_ACCESS_TOKEN; call bash with plugin_ids: ["feishu"] after authorizing Feishu in Plugin Services.',
    );
  }
  return token;
}

function extractPermissionHelp(parsed) {
  if (!parsed || typeof parsed !== 'object') return {};
  const err = parsed.error && typeof parsed.error === 'object' ? parsed.error : null;
  const missingScopes = [];
  const applyUrls = [];
  if (err && Array.isArray(err.permission_violations)) {
    for (const item of err.permission_violations) {
      const scope = item && typeof item.subject === 'string' ? item.subject.trim() : '';
      if (scope && !missingScopes.includes(scope)) missingScopes.push(scope);
    }
  }
  if (err && Array.isArray(err.helps)) {
    for (const item of err.helps) {
      const url = item && typeof item.url === 'string' ? item.url.trim() : '';
      if (url && !applyUrls.includes(url)) applyUrls.push(url);
    }
  }
  const extra = {};
  if (missingScopes.length > 0) extra.missing_scopes = missingScopes;
  if (applyUrls.length > 0) extra.permission_apply_urls = applyUrls;
  return extra;
}

async function feishuRequest(method, apiPath, options) {
  const token = requireToken();
  const url = `${resolveBaseUrl()}${normalizeApiPath(apiPath)}`;
  const headers = Object.assign({ Authorization: `Bearer ${token}` }, (options && options.headers) || {});
  let res;
  try {
    res = await fetch(url, { method, headers, body: options && options.body });
  } catch (err) {
    fail(-100, `network error: ${err && err.message ? err.message : String(err)}`);
  }
  return res;
}

async function parseJsonOrFail(res) {
  const text = await res.text();
  let parsed = null;
  try {
    parsed = JSON.parse(text);
  } catch {
    // Non-JSON handled below.
  }
  if (!res.ok) {
    fail(
      parsed && typeof parsed.code === 'number' ? parsed.code : res.status,
      (parsed && parsed.msg) || `HTTP ${res.status}`,
      Object.assign(
        { http_status: res.status, body: parsed || text.slice(0, 1000) },
        extractPermissionHelp(parsed),
      ),
    );
  }
  if (parsed && typeof parsed.code === 'number' && parsed.code !== 0) {
    fail(
      parsed.code,
      parsed.msg || `Feishu API error ${parsed.code}`,
      Object.assign({ body: parsed }, extractPermissionHelp(parsed)),
    );
  }
  return { text, parsed };
}

async function feishuApi(method, apiPath, rawBody) {
  const upper = String(method || '').trim().toUpperCase();
  if (!ALLOWED_METHODS.has(upper)) {
    fail(-100, `unsupported HTTP method: ${method}`);
  }
  const headers = { Accept: 'application/json' };
  let body;
  if (rawBody !== undefined && rawBody !== '' && upper !== 'GET' && upper !== 'DELETE') {
    try {
      JSON.parse(rawBody);
    } catch {
      fail(-100, 'request body must be valid JSON');
    }
    headers['Content-Type'] = 'application/json; charset=utf-8';
    body = rawBody;
  }
  const res = await feishuRequest(upper, apiPath, { headers, body });
  const { text } = await parseJsonOrFail(res);
  return text;
}

async function feishuDownload(apiPath, outputFile) {
  if (!outputFile) fail(-100, 'Usage: node feishu_api.cjs download <apiPath> <outputFile>');
  const res = await feishuRequest('GET', apiPath, {});
  const contentType = res.headers.get('content-type') || '';
  if (!res.ok || contentType.includes('application/json')) {
    const { text, parsed } = await parseJsonOrFail(res);
    fs.mkdirSync(path.dirname(path.resolve(outputFile)), { recursive: true });
    fs.writeFileSync(outputFile, text, 'utf8');
    return JSON.stringify({ code: 0, saved: outputFile, bytes: Buffer.byteLength(text), content_type: contentType, json: Boolean(parsed) });
  }
  const buf = Buffer.from(await res.arrayBuffer());
  fs.mkdirSync(path.dirname(path.resolve(outputFile)), { recursive: true });
  fs.writeFileSync(outputFile, buf);
  return JSON.stringify({ code: 0, saved: outputFile, bytes: buf.length, content_type: contentType });
}

async function feishuUpload(filePath, parentFolderToken, customName) {
  if (!filePath || !parentFolderToken) {
    fail(-100, 'Usage: node feishu_api.cjs upload <filePath> <parentFolderToken> [fileName]');
  }
  const resolved = path.resolve(filePath);
  if (!fs.existsSync(resolved)) fail(-100, `file not found: ${filePath}`);
  const stat = fs.statSync(resolved);
  if (!stat.isFile()) fail(-100, `not a regular file: ${filePath}`);
  if (stat.size <= 0 || stat.size > MAX_UPLOAD_BYTES) {
    fail(-100, `upload_all requires file size between 1 byte and 20MB (got ${stat.size})`);
  }
  const fileName = (customName || path.basename(resolved)).trim();
  const data = fs.readFileSync(resolved);
  const form = new FormData();
  form.append('file_name', fileName);
  form.append('parent_type', 'explorer');
  form.append('parent_node', parentFolderToken);
  form.append('size', String(stat.size));
  form.append('file', new Blob([data]), fileName);
  const res = await feishuRequest('POST', 'drive/v1/files/upload_all', {
    headers: { Accept: 'application/json' },
    body: form,
  });
  const { text } = await parseJsonOrFail(res);
  return text;
}

function stripReadonlyBlockFields(blocks) {
  if (!Array.isArray(blocks)) return [];
  return blocks.map((blk) => {
    const copy = Object.assign({}, blk);
    if (copy.table && copy.table.property && typeof copy.table.property === 'object') {
      const prop = Object.assign({}, copy.table.property);
      delete prop.merge_info;
      copy.table = Object.assign({}, copy.table, { property: prop });
    }
    return copy;
  });
}

async function feishuWriteMarkdown(documentId, markdownPath, targetBlockId) {
  if (!documentId || !markdownPath) {
    fail(-100, 'Usage: node feishu_api.cjs write-md <documentId> <markdownFilePath> [parentBlockId]');
  }
  const resolved = path.resolve(markdownPath);
  if (!fs.existsSync(resolved)) fail(-100, `markdown file not found: ${markdownPath}`);
  const markdown = fs.readFileSync(resolved, 'utf8');
  if (!markdown.trim()) fail(-100, 'markdown file is empty');

  const convRes = await feishuRequest('POST', 'docx/v1/documents/blocks/convert', {
    headers: { Accept: 'application/json', 'Content-Type': 'application/json; charset=utf-8' },
    body: JSON.stringify({ content_type: 'markdown', content: markdown }),
  });
  const { parsed: conv } = await parseJsonOrFail(convRes);
  const data = (conv && conv.data) || {};
  const firstLevelIds = Array.isArray(data.first_level_block_ids) ? data.first_level_block_ids : [];
  const cleanBlocks = stripReadonlyBlockFields(data.blocks || []);
  if (firstLevelIds.length === 0 || cleanBlocks.length === 0) {
    return JSON.stringify({ code: 0, document_id: documentId, inserted_blocks: 0 });
  }

  const parentId = (targetBlockId || documentId).trim();
  const blockMap = new Map(cleanBlocks.map((b) => [b.block_id, b]));
  const collectSubtree = (rootId, out) => {
    const node = blockMap.get(rootId);
    if (!node) return;
    out.push(node);
    if (Array.isArray(node.children)) {
      for (const cid of node.children) collectSubtree(cid, out);
    }
  };

  // Batch top-level blocks so each descendant call stays well under Feishu's 1000-block limit.
  let inserted = 0;
  let batchRoots = [];
  let batchDesc = [];
  const flush = async () => {
    if (batchRoots.length === 0) return;
    const insRes = await feishuRequest(
      'POST',
      `docx/v1/documents/${encodeURIComponent(documentId)}/blocks/${encodeURIComponent(parentId)}/descendant`,
      {
        headers: { Accept: 'application/json', 'Content-Type': 'application/json; charset=utf-8' },
        body: JSON.stringify({ children_id: batchRoots, descendants: batchDesc, index: -1 }),
      },
    );
    await parseJsonOrFail(insRes);
    inserted += batchDesc.length;
    batchRoots = [];
    batchDesc = [];
  };

  for (const rootId of firstLevelIds) {
    const sub = [];
    collectSubtree(rootId, sub);
    if (batchDesc.length > 0 && batchDesc.length + sub.length > 500) {
      await flush();
    }
    batchRoots.push(rootId);
    batchDesc.push(...sub);
  }
  await flush();

  return JSON.stringify({ code: 0, document_id: documentId, parent_block_id: parentId, inserted_blocks: inserted });
}

async function main() {
  const [, , cmd, arg1, arg2, arg3] = process.argv;
  if (!cmd) {
    fail(
      -100,
      'Usage: node feishu_api.cjs <GET|POST|PUT|PATCH|DELETE|download|upload|write-md> ...',
    );
  }
  const lower = cmd.toLowerCase();
  let text;
  if (lower === 'download') {
    text = await feishuDownload(arg1, arg2);
  } else if (lower === 'upload') {
    text = await feishuUpload(arg1, arg2, arg3);
  } else if (lower === 'write-md') {
    text = await feishuWriteMarkdown(arg1, arg2, arg3);
  } else {
    if (!arg1) {
      fail(-100, 'Usage: node feishu_api.cjs <GET|POST|PUT|PATCH|DELETE> <apiPath> [jsonBody]');
    }
    text = await feishuApi(cmd, arg1, arg2);
  }
  process.stdout.write(text + (text.endsWith('\n') ? '' : '\n'));
}

if (require.main === module) {
  main();
}

module.exports = { feishuApi, normalizeApiPath, extractPermissionHelp, stripReadonlyBlockFields };
