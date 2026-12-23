import type { ClassicRun } from './researchV3Types'

export function factorExpression(operator: string, input: string, period: number) {
  if (!Number.isInteger(period) || period < 1 || period > 120)
    throw new Error('因子窗口须为 1 至 120 个观察日。')
  if (input !== 'change' && input !== 'value') throw new Error('请选择价格或价格日变动。')
  const field = input === 'change' ? 'diff(value,1)' : 'value'
  if (operator === 'ratio') return `ratio(${field},lag(${field},${period}))`
  if (!['lag', 'return', 'rolling_mean', 'volatility', 'diff'].includes(operator))
    throw new Error('请选择已注册的算子。')
  return `${operator === 'return' ? 'returns' : operator}(${field},${period})`
}

export function sameClassicSample(a: ClassicRun, b: ClassicRun) {
  return (
    a.id !== b.id &&
    a.status === 'succeeded' &&
    b.status === 'succeeded' &&
    a.dataset_snapshot.id === b.dataset_snapshot.id &&
    a.dataset_snapshot.content_hash === b.dataset_snapshot.content_hash &&
    a.target === b.target &&
    a.policy_terms?.quantity === b.policy_terms?.quantity &&
    a.policy_terms?.strike === b.policy_terms?.strike &&
    a.splits?.train_end === b.splits?.train_end &&
    a.splits?.validation_end === b.splits?.validation_end &&
    a.splits?.test_end === b.splits?.test_end &&
    a.predictions.length > 0 &&
    a.predictions.length === b.predictions.length &&
    a.predictions.every((row, i) => {
      const other = b.predictions[i]
      return (
        row.date === other.date &&
        row.split === other.split &&
        row.actual === other.actual &&
        row.baseline === other.baseline
      )
    })
  )
}
