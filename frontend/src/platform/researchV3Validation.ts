import type { Run, Sample } from './researchV3Types'

export const factorNames: Record<string, string> = {
  level: '当日价格',
  change: '窗口涨跌额',
  gap: '价格减均线',
  risk: '日变动标准差',
}

export function checkSample(sample: Sample) {
  if (sample?.kind === 'forecast') {
    const cutoff = Date.parse(sample.as_of)
    const available = (value?: string) =>
      !!value && /(?:Z|[+-]\d\d:\d\d)$/.test(value) && Date.parse(value) <= cutoff
    if (
      'holdout' in sample ||
      !sample.history?.every(
        (bar) =>
          bar.source_version && available(bar.source_published_at) && available(bar.first_seen_at),
      )
    )
      throw new Error('样本含未来实值，或存在截至时点尚不可核验的行情。')
  }
  if (
    !sample?.history?.length ||
    sample.history.length < 5 ||
    sample.history.at(-1)?.date !== sample.cutoff ||
    sample.target_dates?.length !== 5 ||
    sample.history.some(
      (bar, i) =>
        !Number.isFinite(bar.value) ||
        bar.value <= 0 ||
        (i > 0 && bar.date <= sample.history[i - 1].date),
    ) ||
    sample.target_dates.some((date, i) => date <= (sample.target_dates[i - 1] ?? sample.cutoff))
  ) {
    throw new Error('缺少有效行情或完整的五个采价日，请核对数据日期。')
  }
}

export function checkRun(run: Run, sample: Sample) {
  if (
    !run?.id ||
    (run.kind === 'forecast' &&
      ('actual' in run ||
        'fixings' in run ||
        'holdout' in sample ||
        run.training_end !== sample.cutoff ||
        run.last_training_origin !== sample.history.at(-6)?.date)) ||
    !sample.id ||
    run.dataset_id !== sample.id ||
    !Number.isFinite(run.prediction) ||
    !Number.isFinite(run.baseline) ||
    !run.validation?.length ||
    run.validation.length !== run.settings?.folds ||
    ![run.metrics?.model, run.metrics?.baseline].every(
      (m) => Number.isFinite(m?.mae) && Number.isFinite(m?.rmse),
    )
  ) {
    throw new Error('测算结果缺少有效价格或验证指标，请重新运行。')
  }
  const history = sample.history
  const mean = (start: number) => history.slice(start, start + 5).reduce((s, r) => s + r.value, 0) / 5
  const close = (a: number, b: number) => Number.isFinite(a) && Math.abs(a - b) < 1e-7
  const invalid = run.validation.some((row, i) => {
    const start = history.length - 5 * (run.validation.length - i)
    return (
      start < 5 ||
      row.training_end !== history[start - 1].date ||
      row.start !== history[start].date ||
      row.end !== history[start + 4].date ||
      !Number.isFinite(row.prediction) ||
      !close(row.baseline, mean(start - 5)) ||
      !close(row.actual, mean(start))
    )
  })
  if (invalid || !close(run.baseline, mean(history.length - 5))) {
    throw new Error('验证窗口或基线与冻结样本不一致，已停止展示。')
  }
  for (const key of ['prediction', 'baseline'] as const) {
    const scores = run.metrics[key === 'prediction' ? 'model' : 'baseline']
    const errors = run.validation.map((row) => row[key] - row.actual)
    const mae = errors.reduce((total, e) => total + Math.abs(e), 0) / errors.length
    const rmse = Math.sqrt(errors.reduce((total, e) => total + e * e, 0) / errors.length)
    // Stored scores are rounded to four decimal places by the service.
    if (Math.abs(mae - scores.mae) > 0.00005001 || Math.abs(rmse - scores.rmse) > 0.00005001) {
      throw new Error('逐窗误差与报告指标不一致，已停止展示。')
    }
  }
}

export function sameWindows(a: Run, b: Run) {
  return (
    a.dataset_id === b.dataset_id &&
    a.settings.folds === b.settings.folds &&
    a.validation.length === b.validation.length &&
    a.baseline === b.baseline &&
    a.validation.every((v, i) => {
      const other = b.validation[i]
      return (
        v.training_end === other.training_end &&
        v.start === other.start &&
        v.end === other.end &&
        v.actual === other.actual &&
        v.baseline === other.baseline
      )
    })
  )
}

export function sameResult(a: Run, b: Run) {
  return (
    sameWindows(a, b) &&
    a.model_version === b.model_version &&
    a.settings.model_id === b.settings.model_id &&
    a.settings.window === b.settings.window &&
    a.settings.alpha === b.settings.alpha &&
    a.settings.neighbors === b.settings.neighbors &&
    a.settings.factors.join() === b.settings.factors.join() &&
    a.prediction === b.prediction &&
    a.validation.every((v, i) => v.prediction === b.validation[i].prediction) &&
    a.metrics.model.mae === b.metrics.model.mae &&
    a.metrics.model.rmse === b.metrics.model.rmse &&
    a.metrics.baseline.mae === b.metrics.baseline.mae &&
    a.metrics.baseline.rmse === b.metrics.baseline.rmse
  )
}
