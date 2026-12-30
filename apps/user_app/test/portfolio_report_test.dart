import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:janus_user_app/final_portfolio_report.dart';
import 'package:janus_user_app/main.dart' as legacy;

class ReportApi extends legacy.Api {
  ReportApi(this.data) : super('test');
  final Map<String, dynamic> data;
  final List<String> requestedPaths = [];
  int get historyRequests => requestedPaths.length;

  @override
  Future<dynamic> get(String path) async {
    if (path.startsWith('/api/v1/me/portfolio/value-history?days=')) {
      requestedPaths.add(path);
      return data;
    }
    return const <String, dynamic>{};
  }
}

Map<String, dynamic> snapshot({bool missingEtf = false, String? cashBalance}) => {
  'positions': [
    {'symbol': '2330', 'stock_name': '台積電', 'currency': 'TWD',
      'instrument_kind': 'EQUITY', 'shares': '10', 'price_status': 'available',
      'market_value': '12000'},
    {'symbol': '0050', 'stock_name': '元大台灣50', 'currency': 'TWD',
      'instrument_kind': 'ETF', 'shares': '10',
      'price_status': missingEtf ? 'missing' : 'available',
      'market_value': missingEtf ? null : '8000'},
  ],
  'items': [
    {'currency': 'TWD', 'market_value': missingEtf ? null : '20000',
      'aggregate_status': missingEtf ? 'withheld' : 'available'},
  ],
  if (cashBalance != null) ...{
    'cash': {
      'cash_status': 'available',
      'cash_balance': cashBalance,
      'currency': 'TWD',
    },
    if (!missingEtf) ...{
      'asset_status': 'available',
      'total_asset_value': '${20000 + int.parse(cashBalance)}',
    },
  },
};

Map<String, dynamic> history({bool single = false}) => {
  'status': single ? 'insufficient_history' : 'available',
  'truncated': false,
  'points': [
    {
      'date': '2026-09-30', 'status': 'available',
      'market_value': '16000', 'cost_basis': '15000',
      'positions': [
        {'symbol': '2330', 'instrument_kind': 'EQUITY',
          'market_value': '10000', 'cost_basis': '9500', 'status': 'available'},
        {'symbol': '0050', 'instrument_kind': 'ETF',
          'market_value': '6000', 'cost_basis': '5500', 'status': 'available'},
      ],
    },
    if (!single)
      {
        'date': '2026-10-30', 'status': 'available',
        'market_value': '20000', 'cost_basis': '18500',
        'positions': [
          {'symbol': '2330', 'instrument_kind': 'EQUITY',
            'market_value': '12000', 'cost_basis': '11000', 'status': 'available'},
          {'symbol': '0050', 'instrument_kind': 'ETF',
            'market_value': '8000', 'cost_basis': '7500', 'status': 'available'},
        ],
      },
  ],
};

void phone(WidgetTester tester) {
  tester.view.physicalSize = const Size(390, 844);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
}

Future<void> open(WidgetTester tester, ReportApi api,
    {bool missingEtf = false, String? cashBalance}) async {
  await tester.pumpWidget(MaterialApp(home: Scaffold(body: SafeArea(
    child: SingleChildScrollView(
      child: Padding(padding: const EdgeInsets.all(12),
        child: FvPortfolioReport(
          api: api,
          snapshot: snapshot(missingEtf: missingEtf, cashBalance: cashBalance),
        )),
    ),
  ))));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('allocation and per-symbol filters on narrow mobile', (tester) async {
    phone(tester);
    final api = ReportApi(history());
    await open(tester, api);
    expect(find.byKey(const Key('portfolio-allocation-pie')), findsOneWidget);
    expect(find.textContaining('20,000'), findsWidgets);
    expect(find.byKey(const Key('portfolio-report-symbol-2330')), findsOneWidget);
    expect(find.byKey(const Key('portfolio-report-symbol-0050')), findsOneWidget);
    await tester.tap(find.byKey(const Key('portfolio-report-etfs')));
    await tester.pumpAndSettle();
    expect(find.textContaining('12,000'), findsWidgets);
  });

  testWidgets('historical view draws only distinct real saved months', (tester) async {
    phone(tester);
    final api = ReportApi(history());
    await open(tester, api);
    await tester.tap(find.text('持股市值走勢'));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('portfolio-value-trend-chart')), findsOneWidget);
    expect(find.textContaining('市值變動包含加碼'), findsOneWidget);
    expect(api.historyRequests, 1);
  });

  testWidgets('missing quote does not contribute fake zero', (tester) async {
    phone(tester);
    await open(tester, ReportApi(history()), missingEtf: true);
    expect(find.textContaining('未計價'), findsWidgets);
    expect(find.textContaining('12,000'), findsWidgets);
  });

  testWidgets('historic sold positions are hidden until explicitly included',
      (tester) async {
    phone(tester);
    final withClosed = history();
    final snapshots = withClosed['points'] as List<dynamic>;
    for (final point in snapshots) {
      (point['positions'] as List<dynamic>).add({
        'symbol': '2412',
        'name': '已出清測試股',
        'instrument_kind': 'EQUITY',
        'market_value': '3000',
        'cost_basis': '2000',
        'status': 'available',
      });
    }
    final api = ReportApi(withClosed);
    await open(tester, api);
    expect(api.historyRequests, 0); // pie view must not read historic marts
    await tester.tap(find.text('持股市值走勢'));
    await tester.pumpAndSettle();
    expect(api.historyRequests, 1);
    expect(find.text('已出清測試股'), findsNothing);
    await tester.ensureVisible(find.byKey(const Key('portfolio-report-include-closed')));
    await tester.tap(find.byKey(const Key('portfolio-report-include-closed')));
    await tester.pumpAndSettle();
    expect(find.text('已出清測試股'), findsOneWidget);
  });

  testWidgets('single historical valuation shows bounded empty state', (tester) async {
    phone(tester);
    await open(tester, ReportApi(history(single: true)));
    await tester.tap(find.text('持股市值走勢'));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('portfolio-value-trend-chart')), findsNothing);
    expect(find.textContaining('至少兩期正式估值'), findsOneWidget);
  });

  testWidgets('allocation includes cash by default and toggles off cleanly', (tester) async {
    phone(tester);
    await open(tester, ReportApi(history()), cashBalance: '5000');
    expect(find.textContaining('25,000'), findsWidgets);
    expect(find.textContaining('20.0%  現金'), findsOneWidget);
    await tester.tap(find.byKey(const Key('portfolio-report-cash')));
    await tester.pumpAndSettle();
    expect(find.textContaining('20,000'), findsWidgets);
    expect(find.textContaining('20.0%  現金'), findsNothing);
  });

  testWidgets('weekly 6-month trend filters old data and switches to monthly all history',
      (tester) async {
    String iso(DateTime d) =>
        '${d.year}-${d.month.toString().padLeft(2, '0')}-${d.day.toString().padLeft(2, '0')}';
    final now = DateTime.now();
    final recentDay = DateTime(now.year, now.month, now.day - 7);
    final recentMonday = DateTime(recentDay.year, recentDay.month, recentDay.day - (recentDay.weekday - 1));
    final recentTuesday = DateTime(recentMonday.year, recentMonday.month, recentMonday.day + 1);
    final oldDay = DateTime(now.year, now.month, now.day - 240);

    Map<String, dynamic> pt(DateTime d, String mv, String cost) => {
      'date': iso(d),
      'status': 'available',
      'market_value': mv,
      'cost_basis': cost,
      'positions': [
        {'symbol': '2330', 'instrument_kind': 'EQUITY',
          'market_value': mv, 'cost_basis': cost, 'status': 'available'},
      ],
    };

    final api = ReportApi({
      'status': 'available',
      'truncated': false,
      'points': [
        pt(oldDay, '10000', '9000'),
        pt(recentMonday, '15000', '14000'),
        pt(recentTuesday, '18000', '14000'),
      ],
    });
    phone(tester);
    await open(tester, api);
    await tester.tap(find.text('持股市值走勢'));
    await tester.pumpAndSettle();
    // Default 6-month weekly view fetches bounded 200-day range only.
    expect(api.requestedPaths, ['/api/v1/me/portfolio/value-history?days=200']);
    // Only one week within the last 6 months (same week deduplicated to latest Tuesday)
    expect(find.byKey(const Key('portfolio-value-trend-chart')), findsNothing);
    expect(find.textContaining('1 個可比週次'), findsOneWidget);

    await tester.tap(find.byKey(const Key('portfolio-trend-range-all')));
    await tester.pumpAndSettle();
    // Switching to full monthly history lazily fetches 1825-day range once.
    expect(api.requestedPaths, [
      '/api/v1/me/portfolio/value-history?days=200',
      '/api/v1/me/portfolio/value-history?days=1825',
    ]);
    expect(find.byKey(const Key('portfolio-value-trend-chart')), findsOneWidget);
    expect(find.textContaining('18,000'), findsOneWidget);
  });

  testWidgets('trend cash toggle shows combined total or bounded empty state when missing',
      (tester) async {
    String iso(DateTime d) =>
        '${d.year}-${d.month.toString().padLeft(2, '0')}-${d.day.toString().padLeft(2, '0')}';
    final now = DateTime.now();
    final w1 = DateTime(now.year, now.month, now.day - 21);
    final w2 = DateTime(now.year, now.month, now.day - 7);

    phone(tester);
    await open(tester, ReportApi({
      'status': 'available',
      'truncated': false,
      'points': [
        {
          'date': iso(w1), 'status': 'available',
          'market_value': '16000', 'cost_basis': '15000',
          'cash_status': 'available', 'cash_balance': '4000',
          'positions': [
            {'symbol': '2330', 'instrument_kind': 'EQUITY',
              'market_value': '16000', 'cost_basis': '15000', 'status': 'available'},
          ],
        },
        {
          'date': iso(w2), 'status': 'available',
          'market_value': '20000', 'cost_basis': '18000',
          'cash_status': 'available', 'cash_balance': '6000',
          'positions': [
            {'symbol': '2330', 'instrument_kind': 'EQUITY',
              'market_value': '20000', 'cost_basis': '18000', 'status': 'available'},
          ],
        },
      ],
    }));
    await tester.tap(find.text('持股市值走勢'));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byKey(const Key('portfolio-report-trend-cash')));
    await tester.tap(find.byKey(const Key('portfolio-report-trend-cash')));
    await tester.pumpAndSettle();
    expect(find.textContaining('總資產（含現金）'), findsWidgets);
    expect(find.text('現金部位'), findsOneWidget);
    expect(find.textContaining('26,000'), findsOneWidget);

    // Without historical cash data, do not fabricate 0.
    await open(tester, ReportApi(history()));
    await tester.tap(find.text('持股市值走勢'));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byKey(const Key('portfolio-report-trend-cash')));
    await tester.tap(find.byKey(const Key('portfolio-report-trend-cash')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('portfolio-value-trend-chart')), findsNothing);
    expect(find.textContaining('至少兩期正式估值'), findsOneWidget);
  });

  testWidgets('sector allocation tab groups holdings into broad categories', (tester) async {
    phone(tester);
    final api = ReportApi(history());
    final snap = <String, dynamic>{
      'positions': [
        {
          'symbol': '2330',
          'stock_name': '台積電',
          'currency': 'TWD',
          'instrument_kind': 'EQUITY',
          'industry_code': '24',
          'industry_name': '半導體業',
          'sector_group': '科技業',
          'shares': '10',
          'price_status': 'available',
          'price_date': '2026-12-30',
          'market_value': '10000',
        },
        {
          'symbol': '2881',
          'stock_name': '富邦金',
          'currency': 'TWD',
          'instrument_kind': 'EQUITY',
          'industry_code': '17',
          'industry_name': '金融保險業',
          'shares': '100',
          'price_status': 'available',
          'price_date': '2026-12-30',
          'market_value': '5000',
        },
        {
          'symbol': '0050',
          'stock_name': '元大台灣50',
          'currency': 'TWD',
          'instrument_kind': 'ETF',
          'shares': '20',
          'price_status': 'available',
          'price_date': '2026-12-30',
          'market_value': '5000',
        },
      ],
      'cash': {
        'cash_status': 'available',
        'cash_balance': '5000',
        'currency': 'TWD',
      },
    };
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SafeArea(
          child: SingleChildScrollView(
            child: Padding(
              padding: const EdgeInsets.all(12),
              child: FvPortfolioReport(api: api, snapshot: snap),
            ),
          ),
        ),
      ),
    ));
    await tester.pumpAndSettle();

    await tester.tap(find.text('產業分類'));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('portfolio-sector-allocation-view')), findsOneWidget);
    expect(find.byKey(const Key('portfolio-sector-allocation-pie')), findsOneWidget);
    expect(find.textContaining('40.0%  科技業（1 檔）'), findsOneWidget);
    expect(find.textContaining('20.0%  金融業（1 檔）'), findsOneWidget);
    expect(find.textContaining('20.0%  ETF（1 檔）'), findsOneWidget);
    expect(find.textContaining('20.0%  現金'), findsOneWidget);
    expect(find.textContaining('台積電'), findsWidgets);
    expect(find.textContaining('富邦金'), findsWidgets);
    expect(tester.takeException(), isNull);
  });
}
