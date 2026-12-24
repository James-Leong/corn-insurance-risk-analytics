import { test } from 'node:test'
import assert from 'node:assert/strict'
import { factorExpression, sameClassicSample } from '../src/platform/researchV3Classic.ts'
import { checkRun, checkSample } from '../src/platform/researchV3Validation.ts'

test('因子只接受已注册算子与合法整数窗口', () => {
  for (const op of ['lag', 'rolling_mean', 'volatility', 'diff'])
    assert.equal(factorExpression(op, 'value', 5), op + '(value,5)')
  assert.equal(factorExpression('return', 'change', 3), 'returns(diff(value,1),3)')
  assert.equal(factorExpression('ratio', 'value', 5), 'ratio(value,lag(value,5))')
  for (const period of [0, 121, 1.5, NaN]) assert.throws(() => factorExpression('lag', 'value', period))
  assert.throws(() => factorExpression('custom', 'value', 1))
})

test('单日赔付须核对样本、观察日、切分及保障条件', () => {
  const run = {
    id: 'a',
    status: 'succeeded',
    dataset_snapshot: { id: 'data', content_hash: 'v1' },
    target: 'payout',
    policy_terms: { quantity: 100, strike: 2250 },
    splits: { train_end: '01', validation_end: '02', test_end: '03' },
    predictions: [{ date: '03', split: 'test', actual: 1, baseline: 2, predicted: 3 }],
  }
  const other = { ...run, id: 'b' }
  assert.equal(sameClassicSample(run, other), true)
  for (const change of [
    { id: 'a' },
    { target: 'price' },
    { policy_terms: { quantity: 50, strike: 2250 } },
    { dataset_snapshot: { id: 'data', content_hash: 'v2' } },
    { splits: { ...run.splits, test_end: '04' } },
    { predictions: [{ ...run.predictions[0], date: '04' }] },
  ])
    assert.equal(sameClassicSample(run, { ...other, ...change }), false)
})

test('预测不依赖未来实值，拒绝混入留出分区、实值或错位训练标签', () => {
  const history = Array.from({ length: 25 }, (_, i) => ({
    date: String(i + 1).padStart(2, '0'),
    value: 100,
  }))
  const sample = { id: 'frozen', history, cutoff: '25', target_dates: ['26', '27', '28', '29', '30'] }
  const run = {
    id: 'run',
    dataset_id: 'frozen',
    kind: 'forecast',
    training_end: '25',
    last_training_origin: '20',
    prediction: 100,
    baseline: 100,
    settings: { folds: 3 },
    metrics: { model: { mae: 0, rmse: 0 }, baseline: { mae: 0, rmse: 0 } },
    validation: [10, 15, 20].map((i) => ({
      training_end: String(i),
      start: String(i + 1),
      end: String(i + 5),
      prediction: 100,
      actual: 100,
      baseline: 100,
    })),
  }
  checkSample(sample)
  checkRun(run, sample)
  assert.throws(() => checkRun(run, { ...sample, holdout: [] }))
  for (const change of [
    { actual: 100 },
    { fixings: [] },
    { last_training_origin: '21' },
    { training_end: '26' },
  ])
    assert.throws(() => checkRun({ ...run, ...change }, sample))
})

test('已发布但晚于冻结时点才入库的行情不得进入新预测', () => {
  const sample = {
    kind: 'forecast',
    cutoff: '2026-10-16',
    as_of: '2026-10-16T18:00:00+08:00',
    target_dates: [19, 20, 21, 22, 23].map((d) => '2026-10-' + d),
    history: [12, 13, 14, 15, 16].map((d) => ({
      date: '2026-10-' + d,
      value: 100,
      source_version: 'v1',
      source_published_at: '2026-10-' + d + 'T15:00:00+08:00',
      first_seen_at: '2026-10-' + d + 'T17:00:00+08:00',
    })),
  }
  checkSample(sample)
  sample.history.at(-1).first_seen_at = '2026-10-17T09:00:00+08:00'
  assert.throws(() => checkSample(sample), /截至时点/)
})
