// k6 load test for the AI for Life API (API Gateway -> Lambda -> S3/DynamoDB).
//
// Safe routes only:
//   POST models/{modality}/latest   read-only (model-dist Lambda: reads a pointer, presigns a URL)
//   POST uploads                    writes ONE small metadata.json under
//                                   app-uploads/raw/<modality>/loadtest-<id>/ (no files, never
//                                   completed, so retraining ignores it). Off with UPLOADS=0.
// Never load-tests exams/{id}/label: that writes training labels and shadow-trial tallies and
// can trigger a real promote/retire dispatch.
//
// Run (see loadtest/README.md):
//   k6 run -e BASE_URL=https://<id>.execute-api.us-east-2.amazonaws.com/v1/ -e PROFILE=steps loadtest/api-load.js
//   API key: set K6_API_KEY in the environment (never on the command line or in git).

import http from 'k6/http';
import { check } from 'k6';
import { Counter, Trend } from 'k6/metrics';

const BASE_URL = (__ENV.BASE_URL || '').replace(/\/?$/, '/');
const API_KEY = __ENV.K6_API_KEY || '';
const PROFILE = __ENV.PROFILE || 'smoke';
const UPLOADS = (__ENV.UPLOADS || '1') !== '0';
const MODALITIES = ['heart', 'lung', 'ear', 'skin'];

// The usage plan allows 5 req/s steady, burst 10 (ingest_api throttle_rate_limit / burst_limit).
const PROFILES = {
  // 30 s at 1 req/s: checks the script, key and routes.
  smoke: [{ target: 1, duration: '30s' }],
  // Under the throttle: how latency, cold starts and concurrency move as load climbs.
  steps: [
    { target: 1, duration: '1m' },
    { target: 3, duration: '2m' },
    { target: 5, duration: '2m' },
    { target: 5, duration: '2m' },
    { target: 0, duration: '30s' },
  ],
  // Past the throttle: shows where API Gateway starts returning 429.
  throttle: [
    { target: 5, duration: '1m' },
    { target: 10, duration: '2m' },
    { target: 20, duration: '2m' },
    { target: 0, duration: '30s' },
  ],
  // Only after raising the usage-plan limits (see README): Lambda / S3 under real load.
  scale: [
    { target: 10, duration: '2m' },
    { target: 50, duration: '3m' },
    { target: 100, duration: '3m' },
    { target: 0, duration: '1m' },
  ],
};

if (!PROFILES[PROFILE]) throw new Error(`PROFILE must be one of ${Object.keys(PROFILES).join(', ')}`);

export const options = {
  scenarios: {
    api: {
      executor: 'ramping-arrival-rate', // fixed request rate, independent of response time
      startRate: 1,
      timeUnit: '1s',
      preAllocatedVUs: 20,
      maxVUs: 300,
      stages: PROFILES[PROFILE],
    },
  },
  thresholds: {
    // Errors other than 429 (throttling is measured separately) must stay rare.
    'unexpected_errors': ['count<5'],
    // p95 latency per route (the model route includes a Lambda + S3 read).
    'http_req_duration{route:models_latest,status:200}': ['p(95)<1500'],
    'http_req_duration{route:uploads,status:200}': ['p(95)<1500'],
  },
  summaryTrendStats: ['avg', 'p(50)', 'p(95)', 'p(99)', 'max'],
  tags: { test: `api-${PROFILE}` },
};

// 404 (no model in a slot) and 429 (throttled) are expected answers, not http_req_failed.
http.setResponseCallback(http.expectedStatuses(200, 404, 429));

const throttled = new Counter('throttled_429');
const unexpected = new Counter('unexpected_errors');
const serverTime = new Trend('server_time_ms', true);

export function setup() {
  if (!BASE_URL.startsWith('https://')) throw new Error('set -e BASE_URL=https://.../v1/');
  if (!API_KEY) throw new Error('set K6_API_KEY in the environment');
}

function headers() {
  return { 'Content-Type': 'application/json', 'x-api-key': API_KEY };
}

function record(res, route, okStatuses) {
  serverTime.add(res.timings.waiting, { route });
  if (res.status === 429) {
    throttled.add(1, { route });
    return;
  }
  const ok = check(res, { [`${route} status ok`]: (r) => okStatuses.includes(r.status) });
  if (!ok) unexpected.add(1, { route, status: String(res.status) });
}

function modelsLatest() {
  const modality = MODALITIES[Math.floor(Math.random() * MODALITIES.length)];
  const slot = Math.random() < 0.5 ? 'current' : 'shadow';
  const res = http.post(`${BASE_URL}models/${modality}/latest`, JSON.stringify({ slot }), {
    headers: headers(),
    tags: { route: 'models_latest', name: 'POST /models/{modality}/latest' },
  });
  // 404 = no model published in that slot for that modality: a valid, expected answer.
  record(res, 'models_latest', [200, 404]);
}

function upload() {
  const id = `loadtest-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
  const modality = MODALITIES[Math.floor(Math.random() * MODALITIES.length)];
  const body = { examId: id, metadata: { modality, loadTest: true }, files: [] };
  const res = http.post(`${BASE_URL}uploads`, JSON.stringify(body), {
    headers: headers(),
    tags: { route: 'uploads', name: 'POST /uploads' },
  });
  record(res, 'uploads', [200, 201]);
}

export default function () {
  // Mix: the phone checks for model updates far more often than it uploads.
  if (UPLOADS && Math.random() < 0.2) upload();
  else modelsLatest();
}
