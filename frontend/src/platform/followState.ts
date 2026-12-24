import { computed } from 'vue'
import { hasQuoteChange, matchesHandoff } from './farmerTrial'
import { useAvailability } from './pilot'
import { expired, quoteDeadline, status, type Proposal, type Workspace } from './v3'

export { matchesHandoff }

const urgent = new Set(['pending', 'supplement', 'quote_changed', 'transferred', 'unverified'])

// 旧接口的 available 同时受归档与目录影响，不能用它推断停售。
function catalogLabel(p: Proposal, bases: Workspace['bases'] | undefined, listed: boolean) {
  if (!bases || !p.basis_id) return '目录待核实'
  if (!listed) return '当前目录未列出原档位'
  if (p.catalog_match === false) return '当前目录条件已变更'
  if (p.catalog_match || p.available) return '档位与当前目录一致'
  return '当前目录有同编号档位'
}

function quoteLabel(p: Proposal, now: number, changed: boolean, needsQuote: boolean) {
  const q = p.quote
  const ended = q.expired || q.status === 'expired' ||
    (Number.isFinite(Date.parse(quoteDeadline(q) ?? '')) && expired(q, now))
  if (changed) return ended ? '保费有变 · 原报价已过期' : '保费有变'
  if (ended) return '原报价已过期'
  if (q.status === 'trial') return '仅试算'
  if (q.status === 'pending') return '待询价'
  if (needsQuote) return '原报价仅供回看'
  return '有效报价'
}

function amount(value?: number | null) {
  if (value == null || value < 0 || !Number.isFinite(value)) return null
  const cents = Math.round(value * 100)
  return Number.isSafeInteger(cents) && cents / 100 === value ? value : null
}

export function useFollowState(workspace: () => Workspace | undefined) {
  const availability = useAvailability(workspace)
  const versions = computed(() => {
    const index = new Map<string, number>()
    for (const p of workspace()?.proposals ?? [])
      index.set(p.proposal_id, Math.max(p.version, p.latest_version ?? 0, index.get(p.proposal_id) ?? 0))
    return index
  })
  const customers = computed(() =>
    new Map(workspace()?.customers?.map((c) => [c.customer_ref, c.label?.trim()])),
  )
  const handoffs = computed(() => new Map(workspace()?.handoffs?.map((h) => [h.handoff_id, h])))

  return (p: Proposal) => {
    const latestVersion = versions.value.get(p.proposal_id) ?? p.version
    const latest = p.version === latestVersion
    const customerName = p.customer_ref ? customers.value.get(p.customer_ref) || p.customer_ref : '未关联'
    const row = p.handoff_id && handoffs.value.get(p.handoff_id)
    const handoff = row && matchesHandoff(p, row) ? row : undefined
    const changed = !!handoff && hasQuoteChange(p, [handoff])
    const originalPremium = amount(p.quote.premium)
    const externalPremium = amount(handoff?.external_premium)
    const difference = originalPremium == null || externalPremium == null
      ? null
      : (Math.round(externalPremium * 100) - Math.round(originalPremium * 100)) / 100

    // 交接后只追踪原流水。目录、版本或报价变化不覆盖保司已回传的进度。
    const inactive = !latest || availability.inactive(p)
    const needsQuote = !latest || changed || (!!p.handoff_id && !handoff) || availability.needsQuote(p)
    const anomaly = handoff?.status === 'settled' && handoff.evidence?.verified === false
    const state = anomaly ? '回执待核实'
      : handoff ? status(handoff.status)
      : p.handoff_id ? '原单待核实'
      : !latest ? '历史版本'
      : needsQuote ? '待重新询价'
      : p.intent ? '已记录意向' : '未记录意向'
    const priority = p.handoff_id ? (anomaly || !handoff || urgent.has(handoff.status) ? 0 : 2) : latest ? 1 : 2
    const completed = handoff?.status === 'issued' || handoff?.status === 'settled'
    const tone = priority === 0 ? 'urgent' : completed ? '' : 'neutral'

    return {
      latest, latestVersion, customerName, handoff, changed, originalPremium, externalPremium, difference,
      archived: p.archived === true,
      catalogLabel: catalogLabel(p, workspace()?.bases, availability.ids.value.has(p.basis_id)),
      quoteLabel: quoteLabel(p, availability.now.value, changed, needsQuote),
      inactive, needsQuote, state, priority, tone,
    }
  }
}
