import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:janus_user_app/final_stock_detail.dart';
import 'package:janus_user_app/stock_technical_summary.dart';

import 'final_visual_test.dart' show FinalFakeApi, mobileView, stockScroll, stockSection;

List<Map<String, dynamic>> _sampleDailyBars(int count, {double startClose = 2000}) {
  final out = <Map<String, dynamic>>[];
  var close = startClose;
  final base = DateTime(2026, 9, 1);
  for (var i = 0; i < count; i++) {
    final day = base.add(Duration(days: i));
    // Gentle rise then sharp drop in last 4 sessions to trigger bear indicators.
    final delta = i < count - 4 ? 4.0 : -22.0;
    final open = close + (delta > 0 ? -2.0 : 4.0);
    close = (close + delta).clamp(100.0, 5000.0);
    final high = (open > close ? open : close) + 8.0;
    final low = (open < close ? open : close) - 6.0;
    out.add({
      'date': day.toIso8601String().substring(0, 10),
      'open': open,
      'high': high,
      'low': low,
      'close': close,
      'volume_shares': 20000000 + i * 100000,
    });
  }
  return out;
}

void main() {
  test('technical summary computes MA, 60-day range, MACD OSC=DIF-DEA and KD accurately', () {
    final bars = parseStockBars(_sampleDailyBars(80));
    final summary = computeStockTechnicalSummary(bars);

    expect(summary.bars.length, 80);
    expect(summary.rangeWindowDays, 60);
    expect(summary.ma5, isNotNull);
    expect(summary.ma20, isNotNull);
    expect(summary.ma60, isNotNull);
    expect(summary.maAlignment, isIn(const ['多頭排列', '空頭排列', '均線糾結']));
    expect(summary.high60, greaterThan(summary.low60!));
    expect(summary.rangePositionPct, inInclusiveRange(0, 100));

    final macd = summary.latestMacd!;
    expect(macd.dif, isNotNull);
    expect(macd.dea, isNotNull);
    expect(macd.osc, closeTo(macd.dif! - macd.dea!, 1e-9));

    final kd = summary.latestKd!;
    expect(kd.k, inInclusiveRange(0, 100));
    expect(kd.d, inInclusiveRange(0, 100));
    expect(summary.overallBias, isIn(const ['偏多', '偏空', '中性']));
    expect(summary.bearConditions, isNotEmpty);
    expect(summary.macdDivergence, isIn(const ['無明顯背離', '疑似底背離', '疑似頂背離']));
  });

  test('short history honestly returns nulls without fabricating MA, MACD or KD', () {
    final tinyBars = parseStockBars(_sampleDailyBars(5));
    final tiny = computeStockTechnicalSummary(tinyBars);
    expect(tiny.ma5, isNotNull);
    expect(tiny.ma20, isNull);
    expect(tiny.ma60, isNull);
    expect(tiny.maAlignment, isNull);
    expect(tiny.latestMacd!.dif, isNull);
    expect(tiny.latestMacd!.osc, isNull);
    expect(tiny.latestKd!.k, isNull);
    expect(tiny.overallBias, isNull);
    expect(tiny.macdDivergence, '資料不足');
    expect(tiny.rangeWindowDays, 5);

    final midBars = parseStockBars(_sampleDailyBars(15));
    final mid = computeStockTechnicalSummary(midBars);
    expect(mid.latestKd!.k, isNotNull);
    expect(mid.latestMacd!.dif, isNull);
  });

  testWidgets('clean StockDetail renders hero, 2x2 KPIs, 60d bar, K+MACD+KD, dividend, intraday tab and watchlist toggle at 390px/200%',
      (tester) async {
    mobileView(tester);
    final api = FinalFakeApi({
      '/api/v1/public/stock-header/2330': {
        'symbol': '2330',
        'stock_name': '台積電',
        'instrument_kind': 'COMMON_STOCK',
        'close': '2010',
        'trade_date': '2026-12-11',
        'previous_close': '2110',
        'change': '-100',
        'change_percent': '-0.0474',
        'price_status': 'available',
      },
      '/api/v1/me/portfolio/snapshot': {'positions': []},
      '/api/v1/public/stocks/2330/price-series?period=day&limit=300': {
        'period': 'day',
        'source_ids': ['twse'],
        'bars': _sampleDailyBars(70),
      },
      '/api/v1/me/stocks/2330/context': {
        'symbol': '2330',
        'watched': true,
        'held': false,
        'can_view_intraday': true,
        'next_dividend': {
          'ex_date': '2027-03-11',
          'cash_dividend_per_share': '9',
          'stock_dividend_ratio': '0',
          'days_until': 80,
        },
        'previous_dividend': {
          'ex_date': '2026-12-10',
          'cash_dividend_per_share': '7',
          'stock_dividend_ratio': '0',
        },
      },
      '/api/v1/me/stocks/2330/intraday': {
        'symbol': '2330',
        'as_of': '2026-12-21',
        'previous_close': '2010',
        'previous_close_date': '2026-12-18',
        'previous_close_source': 'official_previous_close',
        'items': [
          {'date': '2026-12-21T09:00:00+08:00', 'value': '2005', 'source': 'shioaji_kbars'},
          {'date': '2026-12-21T09:01:00+08:00', 'value': '2015', 'source': 'shioaji_kbars'},
        ],
      },
      '/api/v1/me/analysis/2330/changes': {
        'insight_v2': {
          'schema_version': 'insight.v2',
          'summary_30s': {
            'current_state': '短線回測季線附近整理',
            'key_delta': '量能略縮',
            'top_watch': '關注月營收公告',
          },
        },
      },
      '/api/v1/public/stocks/2330/detail-v2': {},
    });

    await tester.pumpWidget(
      MaterialApp(
        builder: (context, child) => MediaQuery(
          data: MediaQuery.of(context).copyWith(
            textScaler: const TextScaler.linear(2.0),
          ),
          child: child!,
        ),
        home: FinalStockDetailPage(api: api, symbol: '2330'),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('stock-clean-hero')), findsOneWidget);
    await tester.tap(find.byKey(const Key('stock-section-summary')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('stock-tech-kpi-grid')), findsOneWidget);
    expect(find.byKey(const Key('stock-range-60d-bar')), findsOneWidget);
    expect(find.byKey(const Key('stock-next-dividend-line')), findsOneWidget);
    expect(find.text('屬性評分（自有規則 v1）'), findsNothing);
    expect(find.text('多空因素健診'), findsNothing);
    expect(api.reads.where((p) => p.contains('/intraday')), isEmpty);
    expect(api.reads.where((p) => p.contains('/model-timeline')), isEmpty);

    await tester.tap(find.byKey(const Key('stock-section-kline')));
    await tester.pumpAndSettle();

    await tester.scrollUntilVisible(
      find.byKey(const Key('fv-clean-kline-chart')),
      180,
      scrollable: stockScroll,
    );
    expect(find.byKey(const Key('fv-clean-kline-chart')), findsOneWidget);
    expect(find.byKey(const Key('fv-clean-macd-chart')), findsOneWidget);
    expect(find.byKey(const Key('fv-clean-kd-chart')), findsOneWidget);

    await tester.scrollUntilVisible(
      find.byKey(const Key('stock-reversal-card')),
      180,
      scrollable: stockScroll,
    );
    expect(find.byKey(const Key('stock-reversal-card')), findsOneWidget);
    await tester.scrollUntilVisible(
      find.byKey(const Key('stock-basis-card')),
      180,
      scrollable: stockScroll,
    );
    expect(find.byKey(const Key('stock-basis-card')), findsOneWidget);
    await tester.scrollUntilVisible(
      find.byKey(const Key('stock-watchlist-toggle-button')),
      180,
      scrollable: stockScroll,
    );
    expect(find.text('從自選清單移除 2330'), findsOneWidget);

    await stockSection(tester, 'intraday');
    expect(api.reads, contains('/api/v1/me/stocks/2330/intraday'));
    await tester.scrollUntilVisible(
      find.byKey(const Key('stock-minute-chart-2330')),
      200,
      scrollable: stockScroll,
    );
    expect(find.byKey(const Key('stock-minute-chart-2330')), findsOneWidget);

    await tester.scrollUntilVisible(
      find.byKey(const Key('stock-watchlist-toggle-button')),
      200,
      scrollable: stockScroll,
    );
    await tester.ensureVisible(find.byKey(const Key('stock-watchlist-toggle-button')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('stock-watchlist-toggle-button')));
    await tester.pumpAndSettle();
    expect(api.deletes, contains('/api/v1/me/watchlist/2330'));
    expect(
      find.descendant(
        of: find.byKey(const Key('stock-watchlist-toggle-button')),
        matching: find.text('加入自選清單 2330'),
      ),
      findsOneWidget,
    );
    expect(find.text('盤中分鐘走勢限本人持股或自選清單標的'), findsOneWidget);

    expect(tester.takeException(), isNull);
  });
}
