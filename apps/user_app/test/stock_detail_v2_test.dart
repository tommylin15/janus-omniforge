import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:janus_user_app/final_stock_detail.dart';
import 'package:janus_user_app/final_stock_detail_v2.dart';
import 'package:janus_user_app/final_stock_fundamentals.dart';

import 'final_visual_test.dart' show FinalFakeApi, mobileView, stockScroll, stockSection;

List<Map<String, dynamic>> _revenueMonths(int count) {
  final out = <Map<String, dynamic>>[];
  var y = 2022;
  var m = 1;
  for (var i = 0; i < count; i++) {
    out.add({
      'date': '$y-${m.toString().padLeft(2, '0')}-28',
      'value': (10000000 + i * 200000).toString(),
    });
    m++;
    if (m > 12) {
      m = 1;
      y++;
    }
  }
  return out;
}

void main() {
  testWidgets('revenue chart shows cumulative YoY, window-high banner (never historical high), and annual mode',
      (tester) async {
    mobileView(tester);
    final points = _revenueMonths(38); // > 3 complete years
    await tester.pumpWidget(MaterialApp(
      home: MediaQuery(
        data: const MediaQueryData(textScaler: TextScaler.linear(2)),
        child: Scaffold(
          body: SingleChildScrollView(
            child: FvRevenueChart(
              points: points,
              monthlyClose: const {'2025-02': 1000},
            ),
          ),
        ),
      ),
    ));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('revenue-window-high-banner')), findsOneWidget);
    expect(find.textContaining('近 38 個月新高'), findsOneWidget);
    expect(find.textContaining('歷史新高'), findsNothing);
    expect(find.text('累計YoY'), findsOneWidget);
    expect(tester.takeException(), isNull);

    await tester.ensureVisible(find.byKey(const Key('revenue-annual')));
    await tester.tap(find.byKey(const Key('revenue-annual')));
    await tester.pumpAndSettle();
    expect(find.text('年營收(億)'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('revenue chart annual mode degrades honestly when < 3 complete years', (tester) async {
    mobileView(tester);
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: FvRevenueChart(points: _revenueMonths(16), monthlyClose: const {}),
        ),
      ),
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('revenue-annual')));
    await tester.pumpAndSettle();
    expect(find.textContaining('需滿 3 個完整年度'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('period K chart renders KD, MACD, and RSI cleanly', (tester) async {
    final bars = [
      for (var i = 0; i < 40; i++)
        {
          'date': '2026-10-${((i % 28) + 1).toString().padLeft(2, '0')}',
          'open': 100 + i * 0.5,
          'high': 103 + i * 0.5,
          'low': 98 + i * 0.5,
          'close': 101 + i * 0.5,
          'volume_shares': 100000 + i * 1000,
          'ma5': 100 + i * 0.5,
        },
    ];
    final payload = {'period': 'day', 'source_ids': ['twse'], 'bars': bars};
    for (final ind in const ['kd', 'macd', 'rsi', 'none']) {
      await tester.pumpWidget(MaterialApp(
        home: Scaffold(
          body: SingleChildScrollView(
            child: FvPeriodKChart(payload: payload, indicator: ind),
          ),
        ),
      ));
      await tester.pumpAndSettle();
      expect(find.byKey(const Key('fv-period-k-chart')), findsOneWidget);
      expect(tester.takeException(), isNull);
    }
  });

  testWidgets('all 7 Stock Detail v2 cards render at 390px and 200% text scale with no overflow',
      (tester) async {
    mobileView(tester);
    final futureDate = DateTime.now().toUtc().add(const Duration(hours: 8, days: 5)).toIso8601String().substring(0, 10);
    await tester.pumpWidget(MaterialApp(
      home: MediaQuery(
        data: const MediaQueryData(textScaler: TextScaler.linear(2)),
        child: Scaffold(
          body: SingleChildScrollView(
            child: Column(
              children: [
              const FvCompanyProfileCard(
                profile: {
                  'market': 'TWSE',
                  'industry_name': '半導體業',
                  'paid_in_capital_twd': '259323649700.00',
                  'issued_shares': 25932364970,
                  'listing_date': '1994-09-05',
                  'as_of_date': '2026-12-20',
                },
                latestClose: 1000,
              ),
              const FvAttributesCard(
                attributes: {
                  'as_of_date': '2026-12-20',
                  'cohort_size': 1900,
                  'scores': {
                    'short_term_score': 75.5,
                    'swing_value_score': 68.2,
                    'dividend_score': 42.1,
                  },
                  'short_term_features': {
                    'avg_day_trade_shares_20d': 5000000,
                    'avg_volume_shares_20d': 25000000,
                    'return_5d_pct': 3.2,
                    'daily_amplitude_pct': 2.1,
                    'volume_change_5d_pct': 12.5,
                  },
                },
              ),
              const FvBullBearCard(
                bullBear: {
                  'rule_version': 'bull-bear-rules-v1',
                  'as_of_date': '2026-12-20',
                  'bull_matched': 3,
                  'bull_evaluated': 5,
                  'bear_matched': 1,
                  'bear_evaluated': 5,
                  'rules': [
                    {'label': '外資近 5 日合計買超', 'side': 'bull', 'status': 'matched', 'evidence': '+10,000 張'},
                    {'label': '融資 5 日增加且股價下跌', 'side': 'bear', 'status': 'unavailable', 'evidence': null},
                  ],
                },
              ),
              const FvPeerPeCard(
                peerPe: {
                  'status': 'available',
                  'industry_name': '半導體業',
                  'symbol_pe': 20.5,
                  'peer_pe_median': 18.0,
                  'peer_pe_p25': 14.0,
                  'peer_pe_p75': 25.0,
                  'relative_to_peer_pct': 13.9,
                  'peer_count': 42,
                  'as_of_date': '2026-12-20',
                },
              ),
              const FvFinancialRatiosCard(
                ratios: {
                  'quarters': [
                    {
                      'period': '2026Q3',
                      'profit_margin_pct': 40.5,
                      'core_business_ratio_pct': 92.1,
                      'roe_ytd_pct': 21.3,
                      'roe_annualized_pct': 28.4,
                      'roa_ytd_pct': 14.2,
                      'debt_ratio_pct': 29.8,
                    },
                  ],
                },
              ),
              const FvTdccChipsCard(
                tdcc: {
                  'data_date': '2026-12-18',
                  'total_holders': 1500000,
                  'major_400_pct': 70.12,
                  'major_400_delta_pct': -0.8,
                  'major_1000_pct': 65.4,
                  'major_1000_delta_pct': -0.5,
                  'retail_10_pct': 12.34,
                  'retail_10_delta_pct': 0.35,
                  'stealth_selling': {'status': 'detected', 'detected': true},
                  'buckets': [
                    {'key': 'le_10', 'label': '10張以下(散戶)', 'pct': 12.34},
                    {'key': 'gt_1000', 'label': '1000張以上(超大戶)', 'pct': 65.4},
                  ],
                },
              ),
              FvInvestorConferenceCard(
                conferences: {
                  'next_conference': {
                    'conference_date': futureDate,
                    'conference_time': '14 時 00 分',
                  },
                  'events': [
                    {
                      'conference_date': futureDate,
                      'conference_time': '14 時 00 分',
                      'subject': '公告本公司召開線上法人說明會',
                      'location': '線上',
                    },
                  ],
                },
              ),
              ],
            ),
          ),
        ),
      ),
    ));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('sdv2-company-profile-card')), findsOneWidget);
    expect(find.byKey(const Key('sdv2-attributes-card')), findsOneWidget);
    expect(find.byKey(const Key('sdv2-bull-bear-card')), findsOneWidget);
    expect(find.byKey(const Key('sdv2-peer-pe-card')), findsOneWidget);
    expect(find.byKey(const Key('sdv2-financial-ratios-card')), findsOneWidget);
    expect(find.byKey(const Key('sdv2-tdcc-chips-card')), findsOneWidget);
    expect(find.byKey(const Key('sdv2-conference-card')), findsOneWidget);
    expect(find.textContaining('偵測大戶調節／散戶接手'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('stock detail chips tab exposes credit chart and TDCC card without fetching notes or events',
      (tester) async {
    mobileView(tester);
    final api = FinalFakeApi({
      '/api/v1/public/stock-header/2330': {'stock_name': '台積電', 'close': 1000, 'instrument_kind': 'COMMON_STOCK'},
      '/api/v1/me/portfolio/snapshot': {'positions': []},
      '/api/v1/public/stocks/2330/detail-v2': {
        'tdcc_chips_v1': {
          'data_date': '2026-12-18',
          'major_400_pct': 70.0,
          'major_1000_pct': 65.0,
          'retail_10_pct': 12.0,
          'total_holders': 1200000,
          'stealth_selling': {'status': 'not_detected', 'detected': false},
          'buckets': [],
        },
      },
      '/api/v1/public/stocks/2330/visual-series?metric=margin_balance&limit=120': {
        'metric': 'margin_balance',
        'unit': 'trading_units',
        'data_as_of': '2026-12-18',
        'data_status': 'available',
        'source_ids': ['twse'],
        'points': [
          {'date': '2026-12-17', 'value': '1000'},
          {'date': '2026-12-18', 'value': '1050'},
        ],
      },
    });
    await tester.pumpWidget(MaterialApp(home: FinalStockDetailPage(api: api, symbol: '2330')));
    await tester.pumpAndSettle();
    await stockSection(tester, 'fundamentals_ai');
    await tester.ensureVisible(find.byKey(const Key('subtab-chips')));
    await tester.tap(find.byKey(const Key('subtab-chips')));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byKey(const Key('visual-tab-margin_balance')));
    await tester.tap(find.byKey(const Key('visual-tab-margin_balance')));
    await tester.pumpAndSettle();
    expect(api.reads.where((p) => p.contains('metric=margin_balance')), isNotEmpty);
    await tester.scrollUntilVisible(find.byKey(const Key('sdv2-tdcc-chips-card')), 180, scrollable: stockScroll);
    expect(find.byKey(const Key('sdv2-tdcc-chips-card')), findsOneWidget);
    expect(api.reads.where((p) => p.contains('/notes?') || p.contains('/events/')), isEmpty);
    expect(tester.takeException(), isNull);
  });
}
