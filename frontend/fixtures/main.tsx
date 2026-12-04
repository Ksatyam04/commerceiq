import { useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { DatasetSettings, NetSales } from '../src';
import { analytics, createSource, scenarios, type Scenario } from './scenarios';
import './page.css';

function InspectScenario({ scenario, onReturn }: { scenario: Scenario; onReturn: () => void }) {
  const source = useMemo(() => createSource(scenario), [scenario]);
  const showChart = scenario === 'ready' || scenario === 'empty-chart';
  return (
    <div className={showChart ? 'workbench with-chart' : 'workbench'}>
      <DatasetSettings source={source} canRename={scenario !== 'viewer'} onReturn={onReturn} />
      {showChart && <NetSales analytics={scenario === 'ready' ? analytics : {
        ...analytics, buckets: [], metrics: [], qualifying_rows: 0,
        filters: { ...analytics.filters, product_id: 'SYNTHETIC-SKU' },
      }} />}
    </div>
  );
}

function FixturePage() {
  const selector = useRef<HTMLSelectElement>(null);
  const requested = new URLSearchParams(window.location.search).get('scenario') ?? 'ready';
  const [scenario, setScenario] = useState<Scenario>(
    Object.hasOwn(scenarios, requested) ? requested as Scenario : 'ready',
  );
  function selectScenario(next: Scenario) {
    setScenario(next);
    const url = new URL(window.location.href);
    url.searchParams.set('scenario', next);
    window.history.replaceState(null, '', url);
  }

  return (
    <>
      <a href="#content" className="skip">Skip to content</a>
      <header className="masthead"><div className="frame">CommerceIQ</div></header>
      <main className="frame" id="content" tabIndex={-1}>
        <div className="page-heading">
          <div>
            <h1>Component checks</h1>
            <p>Isolated synthetic fixtures. No live integrations or persisted changes.</p>
          </div>
          <label className="scenario">Fixture scenario
            <select ref={selector} value={scenario} onChange={(event) => selectScenario(event.target.value as Scenario)}>
              {Object.entries(scenarios).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
        </div>
        <InspectScenario key={scenario} scenario={scenario} onReturn={() => {
          selectScenario('empty');
          selector.current?.focus();
        }} />
      </main>
    </>
  );
}

createRoot(document.getElementById('root')!).render(<FixturePage />);
