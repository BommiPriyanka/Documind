export type Source = { page_number: number; source_text: string; provider?: string; model?: string }
export type Item = Source & {
  position: number; description: string; sku: string | null; quantity: string | null;
  unit_price: string | null; line_total: string | null; unit_of_measure: string | null;
}
export type Extraction = {
  fields: Record<string, string | null>;
  effective_fields?: Record<string, string | null>;
  assistance_status?: string;
  evidence: Partial<Record<string, Source>>;
  items: Item[];
  effective_items?: (Item & { line_key: string })[];
}

const common = [
  ['issue_date', 'Issue date'], ['vendor', 'Vendor'], ['buyer', 'Buyer'],
  ['vendor_tax_id', 'Vendor tax ID'], ['buyer_tax_id', 'Buyer tax ID'], ['currency', 'Currency'],
  ['subtotal', 'Subtotal'], ['discount', 'Discount'], ['tax', 'Tax'],
  ['shipping', 'Shipping'], ['printed_total', 'Printed total'], ['calculated_total', 'Calculated total'],
]
const money = new Set(['subtotal', 'discount', 'tax', 'shipping', 'printed_total', 'calculated_total'])

export function formatMoney(value: string, currency: string | null) {
  const [whole, fraction] = value.split('.')
  if (!currency) return value.replace(/\.0+$/, '')
  const formatter = new Intl.NumberFormat(currency === 'INR' ? 'en-IN' : 'en', {
    style: 'currency', currency, minimumFractionDigits: 0, maximumFractionDigits: 0,
  })
  const formatted = formatter.formatToParts(whole === '-0' ? -0 : BigInt(whole))
  const digits = fraction?.replace(/0+$/, '')
  if (!digits) return formatted.map(part => part.value).join('')
  const lastDigit = formatted.map(part => part.type).lastIndexOf('integer')
  return formatted.map((part, index) => part.value + (index === lastDigit ? '.' + digits : '')).join('')
}

export function fieldLabels(kind: string) {
  return kind === 'invoice'
    ? [['document_number', 'Invoice number'], ['po_reference', 'PO reference'], ['due_date', 'Due date'], ...common]
    : [['document_number', 'Purchase order number'], ['delivery_date', 'Delivery date'],
       ['payment_terms', 'Payment terms'], ...common]
}

const assistanceMessages: Record<string, string> = {
  assisted: 'Local Ollama suggestions were checked against the page text.',
  unavailable: 'Local Ollama was unavailable. Rule-based results are shown.',
  invalid_output: 'Local Ollama returned invalid output. Rule-based results are shown.',
  no_verified_suggestions: 'Local Ollama supplied no suggestions that could be verified.',
}

export function ExtractedFields({ extraction, kind, onSource, correctedFields }: {
  extraction: Extraction; kind: string; onSource: (source: Source) => void; correctedFields: Set<string>;
}) {
  const { fields, evidence } = extraction
  const items = extraction.effective_items ?? extraction.items
  const labels = fieldLabels(kind)
  const effective = extraction.effective_fields ?? fields
  const assistance = extraction.assistance_status && assistanceMessages[extraction.assistance_status]
  return <>
    {assistance && <p className="assistance-status">{assistance}</p>}
    {fields.validation_warning && <p role="status" className="error">{fields.validation_warning}</p>}
    <dl className="field-list">
      {labels.map(([key, label]) => {
        const source = evidence[key]
        const value = effective[key]
        const corrected = correctedFields.has(key)
        return <div key={key}>
          <dt>{label}</dt>
          <dd>
            <span><span>{value && money.has(key) ? formatMoney(value, effective.currency) : value ?? '—'}</span>
              {source?.provider === 'ollama' && <small className="llm-source" title={source.model}>Ollama · source verified</small>}
              {corrected && <small className="corrected-value">Corrected · extracted {fields[key] ?? '—'}</small>}</span>
            {source && <button className="source-link" onClick={() => onSource(source)}
              aria-label={label + (corrected ? ' original source, page ' : ' source, page ') + source.page_number}>Page {source.page_number}</button>}
          </dd>
        </div>
      })}
    </dl>
    <h3 className="item-heading">Line items</h3>
    {items.length === 0 ? <p>No line items recognized.</p> : <ul className="extracted-items">{items.map((item, index) => {
      const original = extraction.items[index]
      const corrected = item.sku !== original.sku || item.quantity !== original.quantity || item.unit_price !== original.unit_price
      return <li key={item.position}>
        <div className="extracted-item-header">
          <div>
            <strong>{item.description}</strong>
            {item.sku && <small>SKU {item.sku}</small>}
            {corrected && <small className="match-level">Corrected</small>}
          </div>
          <button className="source-link" onClick={() => onSource(item)}>Page {item.page_number}</button>
        </div>
        <dl className="extracted-item-values">
          <div><dt>Quantity</dt><dd>{[item.quantity?.replace(/\.0+$/, ''), item.unit_of_measure].filter(Boolean).join(' ') || '—'}</dd></div>
          <div><dt>Unit price</dt><dd>{item.unit_price ? formatMoney(item.unit_price, fields.currency) : '—'}</dd></div>
          <div><dt>Line total</dt><dd>{item.line_total ? formatMoney(item.line_total, fields.currency) : '—'}</dd></div>
        </dl>
      </li>
    })}</ul>}
  </>
}
