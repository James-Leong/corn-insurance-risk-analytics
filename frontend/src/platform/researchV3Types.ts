export type Bar = {
  date: string
  value: number
  source_version?: string
  first_seen_at?: string
  source_published_at?: string
}
export type Sample = {
  id?: string
  judgment_id?: string
  kind?: 'forecast'
  ticker: string
  price_field: string
  start_date: string
  cutoff: string
  as_of: string
  history: Bar[]
  content_hash: string
  data_version: string
  target_dates: string[]
  warning: string
}
export type Catalog = {
  default_ticker?: string | null
  default_cutoff?: string | null
  dates: Record<string, string[]>
  models: Record<string, string>
  factors: Record<string, string>
}
export type Settings = {
  model_id: string
  factors: string[]
  window: number
  folds: number
  alpha?: number
  neighbors?: number
}
type Metrics = { mae: number; rmse: number }
export type Run = {
  kind?: 'forecast' | 'replay'
  id: string
  created_at: string
  dataset_id: string
  prediction: number
  baseline: number
  settings: Settings
  model_name: string
  model_version: string
  training_count: number
  last_training_origin: string
  training_end: string
  factor_values: Record<string, number>
  metrics: { model: Metrics; baseline: Metrics }
  validation: {
    training_end: string
    start: string
    end: string
    prediction: number
    baseline: number
    actual: number
  }[]
}
export type Replay = { id?: string; actual: number; fixings: Bar[] }
export type Report = Run &
  Partial<Pick<Replay, 'actual' | 'fixings'>> & {
    share_scope: 'private' | 'team'
    project_id: string
    status: 'succeeded'
    report_id: string
    content_hash: string
    data_version: string
    as_of: string
    ticker: string
    price_field: string
    target_dates: string[]
    aggregation: string
    unit: string
    eligible: boolean
    name: string
    conclusion: string
    scope: string
    run_id: string
    computed_at: string
    dataset: Sample
    product_version: string | null
  }

export type ReportSummary = Omit<Report, 'dataset' | 'validation'>
export type ReportEntry =
  | ReportSummary
  | (Pick<Report, 'id' | 'name' | 'scope'> & {
      status: 'invalid'
      eligible: false
    })

export type Version = { id: string; name: string; version: number }
export type ClassicDataset = Version & {
  row_count: number
  content_hash: string
  query: { as_of: string; availability_mode: string }
  series: { name: string; field: string; kind: string }
  observations: import('./types').Observation[]
  warnings: string[]
}
export type ClassicFactor = Version & { expression: string }
export type ClassicRun = Version & {
  status: string
  message: string
  warnings: string[]
  model_id: string
  model_version: string
  target: string
  unit: string
  parameters: { window?: number; alpha?: number }
  policy_terms?: { strike: number; quantity: number }
  dataset_snapshot: ClassicDataset
  factor_snapshots: ClassicFactor[]
  metrics: { model?: Metrics; baseline?: Metrics }
  validation: { notice?: string; previously_exposed_count?: number }
  splits?: {
    train_end: string
    validation_end: string
    test_end: string
    counts: { train: number; validation: number; test: number }
  }
  predictions: {
    date: string
    feature_cutoff: string
    split: 'train' | 'validation' | 'test'
    predicted: number
    actual: number
    baseline: number
  }[]
}
export type ClassicReport = Version & {
  run_snapshot: ClassicRun
  share_scope: string
  conclusion: string
}

export type Scenario = {
  run_id: string
  prediction: number
  unit: string
  target_dates: string[]
  items: {
    basis_id: string
    product_version: string
    guarantee_price: number
    insured_tons: number
    payout: number
  }[]
}
