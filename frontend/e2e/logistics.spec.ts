import { expect, test, type Page } from '@playwright/test';

interface MockLogisticsOptions {
  emptyInitially?: boolean;
  enforce409OnFirstDispatch?: boolean;
}

async function installLogisticsApiMock(page: Page, options: MockLogisticsOptions = {}) {
  let isEmpty = options.emptyInitially ?? false;
  let shipmentStatus: 'DELAYED' | 'IN_TRANSIT' = 'DELAYED';
  let exceptionStatus: 'OPEN' | 'ACKNOWLEDGED' | 'RESOLVED' = 'OPEN';
  let commStatus: 'PENDING_APPROVAL' | 'APPROVED' | 'SENT' = 'PENDING_APPROVAL';
  let simulated409AlreadyTriggered = false;

  const capturedRequests: { method: string; path: string; body: unknown }[] = [];

  const events = [
    {
      id: 'ev-1',
      shipment_id: 'shp-1',
      source_format: 'EDI_214',
      raw_code: 'SD',
      normalized_status: 'DELAYED',
      reason_code: 'WEATHER',
      location: 'North Platte, NE',
      event_timestamp: '2026-12-27T12:00:00Z',
      reported_eta: '2026-12-28T19:00:00Z',
      notes: 'EDI 214 AT7=SD; Reason=WEATHER',
      raw_payload: '{}',
      created_at: '2026-12-27T12:00:00Z',
    },
  ];

  const recommendations = [
    {
      id: 'rec-1',
      shipment_id: 'shp-1',
      origin_region: 'Los Angeles, CA',
      destination_region: 'Chicago, IL',
      objective: 'BALANCED',
      recommended_lane_id: 'lane-1',
      recommended_carrier_scac: 'BNSF',
      recommended_carrier_name: 'BNSF Cold Intermodal',
      recommended_mode: 'INTERMODAL',
      estimated_cost_usd: 2890,
      estimated_transit_hours: 64,
      estimated_reliability: 0.96,
      estimated_carbon_kg: 2436,
      composite_score: 86.4,
      alternatives: [],
      rationale: 'Selected BNSF Cold Intermodal to avoid I-80 winter storm corridor.',
      llm_provider: 'mock',
      status: 'PENDING_REVIEW',
      reviewed_by: null as string | null,
      review_notes: null as string | null,
      created_at: '2026-12-27T12:00:00Z',
      reviewed_at: null as string | null,
    },
  ];

  const baseShipment = () => ({
    id: 'shp-1',
    reference_number: 'SHP-2026-1001',
    bol_number: 'BOL-9011001',
    pro_number: 'PRO-7701',
    carrier_scac: 'CRST',
    carrier_name: 'CrestLine Cold Chain',
    mode: 'FTL',
    origin: 'Los Angeles, CA',
    destination: 'Chicago, IL',
    last_location: events[0].location,
    status: shipmentStatus,
    sla_eta: '2026-12-28T10:00:00Z',
    current_eta: '2026-12-28T19:00:00Z',
    delay_minutes: 540,
    weight_lbs: 34500,
    temperature_controlled: true,
    created_at: '2026-12-27T10:00:00Z',
    updated_at: '2026-12-27T12:00:00Z',
  });

  await page.route('**/api/v1/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const method = request.method().toUpperCase();

    let parsedBody: unknown = null;
    if (request.postData()) {
      try {
        parsedBody = request.postDataJSON();
      } catch {
        parsedBody = request.postData();
      }
    }
    capturedRequests.push({ method, path, body: parsedBody });

    const json = (data: unknown, status = 200) =>
      route.fulfill({
        status,
        contentType: 'application/json',
        body: JSON.stringify(data),
      });

    if (path === '/api/v1/health') {
      return json({
        status: 'ok',
        service: 'ai-logistics-coordinator',
        app_name: 'AI Logistics Coordinator',
        version: '1.1.0',
        environment: 'test',
        llm_provider: 'mock',
        database: 'ok',
        auth_enabled: false,
        rate_limit_enabled: true,
        otel_enabled: false,
      });
    }

    if (path === '/api/v1/auth/me') {
      return json({
        username: 'dev-admin',
        role: 'ADMIN',
        auth_method: 'dev_anonymous',
        authenticated: false,
        auth_enabled: false,
      });
    }

    if (path === '/api/v1/demo/seed' && method === 'POST') {
      isEmpty = false;
      return json({
        seeded: true,
        message: 'Seeded demo workspace.',
        counts: { shipments: 5 },
      });
    }

    if (path === '/api/v1/dashboard/summary') {
      const pendingRecs = isEmpty
        ? 0
        : recommendations.filter((r) => r.status === 'PENDING_REVIEW').length;
      return json({
        total_shipments: isEmpty ? 0 : 5,
        delayed_shipments: isEmpty ? 0 : 3,
        open_tracking_exceptions: isEmpty ? 0 : exceptionStatus === 'RESOLVED' ? 0 : 2,
        critical_exceptions: isEmpty ? 0 : exceptionStatus === 'RESOLVED' ? 0 : 1,
        active_disruptions: isEmpty ? 0 : 2,
        pending_route_recommendations: pendingRecs,
        pending_comm_approvals: isEmpty ? 0 : commStatus === 'PENDING_APPROVAL' ? 1 : 0,
        sent_comms: commStatus === 'SENT' ? 1 : 0,
        open_inventory_alerts: isEmpty ? 0 : 2,
        inventory_exposure_usd: isEmpty ? 0 : 2775.0,
        total_audit_entries: isEmpty ? 0 : 18,
        recent_audit_logs: isEmpty
          ? []
          : [
              {
                id: 'aud-1',
                sequence_number: 18,
                entity_type: 'shipment',
                entity_id: 'shp-1',
                action: 'EVENT_INGESTED',
                actor: 'edi-gateway',
                previous_state: 'IN_TRANSIT',
                new_state: 'DELAYED',
                details: {},
                prev_hash: 'GENESIS',
                entry_hash: 'abcdef1234567890abcdef1234567890',
                created_at: '2026-12-27T12:00:00Z',
              },
            ],
      });
    }

    if (path === '/api/v1/tracking/shipments/shp-1') {
      return json({
        ...baseShipment(),
        events,
        exceptions: [],
      });
    }

    if (path === '/api/v1/tracking/shipments') {
      return json(isEmpty ? [] : [baseShipment()]);
    }

    if (path === '/api/v1/tracking/edi214' && method === 'POST') {
      events.unshift({
        id: `ev-${events.length + 1}`,
        shipment_id: 'shp-1',
        source_format: 'EDI_214',
        raw_code: 'SD',
        normalized_status: 'DELAYED',
        reason_code: 'WEATHER',
        location: 'Omaha, NE',
        event_timestamp: '2026-12-27T15:30:00Z',
        reported_eta: '2026-12-29T06:00:00Z',
        notes: 'Ingested X12 EDI 214 milestone from Omaha, NE',
        raw_payload: JSON.stringify(parsedBody ?? {}),
        created_at: '2026-12-27T15:30:00Z',
      });
      shipmentStatus = 'DELAYED';
      return json({ event: events[0], shipment: baseShipment(), exception: null });
    }

    if (path === '/api/v1/tracking/exceptions') {
      return json(
        isEmpty
          ? []
          : [
              {
                id: 'exc-1',
                shipment_id: 'shp-1',
                exception_type: 'WEATHER_DISRUPTION',
                severity: 'CRITICAL',
                status: exceptionStatus,
                delay_minutes: 540,
                summary: 'Winter storm delay near North Platte, NE',
                resolution_notes:
                  exceptionStatus === 'RESOLVED'
                    ? 'Resolved by dispatcher in control tower.'
                    : null,
                detected_at: '2026-12-27T12:00:00Z',
                resolved_at: exceptionStatus === 'RESOLVED' ? '2026-12-27T16:00:00Z' : null,
              },
            ]
      );
    }

    if (path === '/api/v1/tracking/exceptions/exc-1' && method === 'PATCH') {
      const body = (parsedBody ?? {}) as { status?: 'ACKNOWLEDGED' | 'RESOLVED' };
      if (body.status) {
        exceptionStatus = body.status;
      }
      return json({ id: 'exc-1', status: exceptionStatus });
    }

    if (path === '/api/v1/routing/lanes') {
      return json(
        isEmpty
          ? []
          : [
              {
                id: 'lane-1',
                carrier_scac: 'BNSF',
                carrier_name: 'BNSF Cold Intermodal',
                origin_region: 'Los Angeles, CA',
                destination_region: 'Chicago, IL',
                mode: 'INTERMODAL',
                base_rate_usd: 2490,
                fuel_surcharge_pct: 9,
                transit_hours: 56,
                on_time_rate: 0.96,
                carbon_kg_per_ton_mile: 0.06,
                supports_reefer: true,
                max_weight_lbs: 44000,
                disruption_risk_score: 0.08,
                active: true,
                created_at: '2026-12-27T10:00:00Z',
              },
              {
                id: 'lane-2',
                carrier_scac: 'JBHT',
                carrier_name: 'J.B. Hunt Expedited Team',
                origin_region: 'Los Angeles, CA',
                destination_region: 'Chicago, IL',
                mode: 'FTL',
                base_rate_usd: 3450,
                fuel_surcharge_pct: 12,
                transit_hours: 38,
                on_time_rate: 0.98,
                carbon_kg_per_ton_mile: 0.14,
                supports_reefer: true,
                max_weight_lbs: 42000,
                disruption_risk_score: 0.12,
                active: true,
                created_at: '2026-12-27T10:00:00Z',
              },
            ]
      );
    }

    if (path === '/api/v1/routing/disruptions') {
      return json(
        isEmpty
          ? []
          : [
              {
                id: 'dis-1',
                region: 'Chicago, IL',
                disruption_type: 'WEATHER',
                severity: 'HIGH',
                added_transit_hours: 6,
                cost_surcharge_pct: 5,
                description: 'Lake-effect snow slowing terminal gate turns.',
                active: true,
                created_at: '2026-12-27T11:00:00Z',
              },
            ]
      );
    }

    if (path === '/api/v1/routing/optimize' && method === 'POST') {
      const body = (parsedBody ?? {}) as { objective?: string };
      const newRec = {
        id: 'rec-2',
        shipment_id: 'shp-1',
        origin_region: 'Los Angeles, CA',
        destination_region: 'Chicago, IL',
        objective: body.objective ?? 'FASTEST_TRANSIT',
        recommended_lane_id: 'lane-2',
        recommended_carrier_scac: 'JBHT',
        recommended_carrier_name: 'J.B. Hunt Expedited Team',
        recommended_mode: 'FTL',
        estimated_cost_usd: 3864,
        estimated_transit_hours: 44,
        estimated_reliability: 0.98,
        estimated_carbon_kg: 3120,
        composite_score: 91.5,
        alternatives: [],
        rationale: 'Selected J.B. Hunt Expedited Team for fastest SLA recovery window.',
        llm_provider: 'mock',
        status: 'PENDING_REVIEW',
        reviewed_by: null as string | null,
        review_notes: null as string | null,
        created_at: '2026-12-27T16:00:00Z',
        reviewed_at: null as string | null,
      };
      recommendations.unshift(newRec);
      return json(newRec, 201);
    }

    if (path === '/api/v1/routing/recommendations') {
      return json(isEmpty ? [] : recommendations);
    }

    if (path.startsWith('/api/v1/routing/recommendations/') && path.endsWith('/decision')) {
      const recId = path.split('/')[5];
      const body = (parsedBody ?? {}) as { decision?: 'APPROVED' | 'REJECTED' };
      const target = recommendations.find((r) => r.id === recId);
      if (target && body.decision) {
        target.status = body.decision;
        target.reviewed_by = 'dispatcher-ui';
      }
      return json(target ?? { id: recId, status: body.decision ?? 'APPROVED' });
    }

    if (path === '/api/v1/comms') {
      return json(
        isEmpty
          ? []
          : [
              {
                id: 'comm-1',
                shipment_id: 'shp-1',
                comm_type: 'DELAY_ESCALATION',
                channel: 'EMAIL',
                recipient_name: 'CrestLine Control Desk',
                recipient_contact: 'ops@crestline-example.com',
                subject: 'SLA Delay Escalation — SHP-2026-1001',
                body: 'Grounded carrier escalation for BOL-9011001 / PRO-7701.',
                grounding_facts: {
                  bol_number: 'BOL-9011001',
                  pro_number: 'PRO-7701',
                  delay_minutes: 540,
                },
                llm_provider: 'mock',
                llm_model: 'deterministic-logistics-v1',
                pii_redacted: false,
                redacted_categories: [],
                status: commStatus,
                created_by: 'demo-seed',
                reviewed_by: commStatus === 'PENDING_APPROVAL' ? null : 'dispatcher-ui',
                review_notes: null,
                external_message_id: commStatus === 'SENT' ? 'MSG-COMM1' : null,
                delivery_attempts: commStatus === 'SENT' ? 1 : 0,
                created_at: '2026-12-27T12:00:00Z',
                reviewed_at: null,
                sent_at: commStatus === 'SENT' ? '2026-12-27T16:15:00Z' : null,
              },
            ]
      );
    }

    if (path === '/api/v1/comms/comm-1/decision' && method === 'POST') {
      const body = (parsedBody ?? {}) as { decision?: 'APPROVED' | 'REJECTED' };
      commStatus = body.decision === 'APPROVED' ? 'APPROVED' : 'PENDING_APPROVAL';
      return json({ id: 'comm-1', status: commStatus });
    }

    if (path === '/api/v1/comms/comm-1/send' && method === 'POST') {
      if (commStatus !== 'APPROVED') {
        return json(
          {
            detail:
              'Communication must be APPROVED by a human dispatcher before sending (current status: PENDING_APPROVAL).',
          },
          409
        );
      }
      if (options.enforce409OnFirstDispatch && !simulated409AlreadyTriggered) {
        simulated409AlreadyTriggered = true;
        return json(
          {
            detail:
              'Approval gate conflict (HTTP 409): approval token requires re-confirmation before carrier dispatch.',
          },
          409
        );
      }
      commStatus = 'SENT';
      return json({
        id: 'comm-1',
        status: 'SENT',
        external_message_id: 'MSG-COMM1',
        delivery_attempts: 1,
      });
    }

    if (path === '/api/v1/inventory/reconciliations') return json([]);
    if (path === '/api/v1/inventory/alerts') return json([]);
    if (path.startsWith('/api/v1/memory')) return json([]);
    if (path.startsWith('/api/v1/audit/verify')) {
      return json({ valid: true, checked_entries: 18, first_broken_id: null });
    }
    if (path.startsWith('/api/v1/audit')) return json([]);

    return json({});
  });

  return { capturedRequests };
}

test.describe('AI Logistics Coordinator Control Tower E2E', () => {
  test('renders control tower dashboard and seeds demo logistics scenario', async ({ page }) => {
    const { capturedRequests } = await installLogisticsApiMock(page, { emptyInitially: true });

    await page.goto('/');

    await expect(page.getByRole('heading', { name: 'AI Logistics Coordinator' })).toBeVisible();
    await expect(page.getByText('API Healthy (mock)')).toBeVisible();
    await expect(page.getByText('Empty Control Tower Workspace')).toBeVisible();

    await page.getByRole('button', { name: 'Load Demo Logistics Scenario' }).click();

    await expect(page.getByText('Empty Control Tower Workspace')).toBeHidden();
    await expect(page.getByText('3 delayed or in exception')).toBeVisible();
    await expect(page.getByText('$2,775')).toBeVisible();
    await expect(page.getByText('EVENT_INGESTED')).toBeVisible();

    expect(
      capturedRequests.some((req) => req.method === 'POST' && req.path === '/api/v1/demo/seed')
    ).toBeTruthy();
  });

  test('ingests X12 EDI 214 freight tracking milestone and resolves exception', async ({ page }) => {
    const { capturedRequests } = await installLogisticsApiMock(page);

    await page.goto('/');
    await expect(page.getByText('API Healthy (mock)')).toBeVisible();

    const nav = page.getByRole('navigation', { name: 'Control tower sections' });
    await nav.getByRole('button', { name: /Freight Tracking/i }).click();

    await expect(page.getByRole('heading', { name: 'SHP-2026-1001' })).toBeVisible();
    await expect(page.getByText('BOL-9011001')).toBeVisible();
    await expect(page.getByText('WEATHER_DISRUPTION')).toBeVisible();

    await page.getByRole('button', { name: 'Sample EDI 214' }).click();
    await page.getByRole('button', { name: 'Ingest EDI 214 Payload' }).click();

    await expect(page.getByText('Ingested X12 EDI 214 milestone from Omaha, NE')).toBeVisible();
    const ediReq = capturedRequests.find(
      (req) => req.method === 'POST' && req.path === '/api/v1/tracking/edi214'
    );
    expect(ediReq).toBeDefined();
    expect(String((ediReq?.body as { raw_edi_214?: string })?.raw_edi_214 ?? '')).toContain(
      'B10*PRO-7701*BOL-9011001*CRST~'
    );

    await page.getByRole('button', { name: 'Resolve' }).click();
    await expect(
      page.getByText('Resolved: Resolved by dispatcher in control tower.')
    ).toBeVisible();
  });

  test('runs multi-constraint route optimization and approves carrier recommendation', async ({
    page,
  }) => {
    const { capturedRequests } = await installLogisticsApiMock(page);

    await page.goto('/');
    await expect(page.getByText('API Healthy (mock)')).toBeVisible();

    const nav = page.getByRole('navigation', { name: 'Control tower sections' });
    await nav.getByRole('button', { name: /Route Optimizer/i }).click();

    await expect(page.getByText('Multi-Constraint Route Optimizer')).toBeVisible();
    await page.getByLabel('Optimization Objective').selectOption('FASTEST_TRANSIT');
    await page.getByRole('button', { name: 'Run Route Optimization' }).click();

    await expect(
      page.getByText('Selected J.B. Hunt Expedited Team for fastest SLA recovery window.')
    ).toBeVisible();

    const optReq = capturedRequests.find(
      (req) => req.method === 'POST' && req.path === '/api/v1/routing/optimize'
    );
    expect((optReq?.body as { objective?: string })?.objective).toBe('FASTEST_TRANSIT');

    const firstApproveBtn = page.getByRole('button', { name: 'Approve Route' }).first();
    await firstApproveBtn.click();

    expect(
      capturedRequests.some(
        (req) =>
          req.method === 'POST' && req.path === '/api/v1/routing/recommendations/rec-2/decision'
      )
    ).toBeTruthy();
    await expect(page.getByText('APPROVED').first()).toBeVisible();
  });

  test('enforces HTTP 409 HITL approval gate before dispatching carrier comms', async ({
    page,
  }) => {
    await installLogisticsApiMock(page, { enforce409OnFirstDispatch: true });

    await page.goto('/');
    await expect(page.getByText('API Healthy (mock)')).toBeVisible();

    const nav = page.getByRole('navigation', { name: 'Control tower sections' });
    await nav.getByRole('button', { name: /Carrier Comms/i }).click();

    // Unapproved draft is UI-locked and backend returns HTTP 409 Conflict if send is attempted early
    await expect(page.getByText('Human-in-the-Loop Gating Enforced')).toBeVisible();
    await expect(page.getByText('Send locked until approved')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Dispatch to Carrier' })).toHaveCount(0);

    const earlySend = await page.evaluate(async () => {
      const res = await fetch('/api/v1/comms/comm-1/send', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ actor: 'e2e-bypass-check' }),
      });
      return { status: res.status, body: (await res.json()) as { detail: string } };
    });
    expect(earlySend.status).toBe(409);
    expect(earlySend.body.detail).toContain('APPROVED');

    // Approve draft -> Dispatch button unlocks; surface HTTP 409 alert cleanly, then succeed on retry
    await page.getByRole('button', { name: 'Approve Draft' }).click();
    const dispatchButton = page.getByRole('button', { name: 'Dispatch to Carrier' });
    await expect(dispatchButton).toBeVisible();

    await dispatchButton.click();
    await expect(page.getByRole('alert')).toContainText('Approval gate conflict (HTTP 409)');

    await dispatchButton.click();
    await expect(page.getByText('Sent ID: MSG-COMM1 (1 attempt)')).toBeVisible();
  });
});
