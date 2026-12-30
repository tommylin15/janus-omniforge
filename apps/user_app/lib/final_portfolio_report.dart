import 'dart:math' as math;

import 'package:flutter/material.dart';

import 'final_charts.dart' show fvChartNumber;
import 'final_visual_common.dart';
import 'main.dart' as legacy;

/// Portfolio report: live allocation + true stored Mart valuations only.
/// Numbers calculated for selected slices are chart presentation sub-totals,
/// never a replacement for backend authoritative portfolio totals.
class FvPortfolioReport extends StatefulWidget {
  const FvPortfolioReport({required this.api, required this.snapshot, super.key});

  final legacy.Api api;
  final Map<String, dynamic> snapshot;

  @override
  State<FvPortfolioReport> createState() => _FvPortfolioReportState();
}

class _FvPortfolioReportState extends State<FvPortfolioReport> {
  int tab = 0;
  bool equities = true;
  bool etfs = true;
  bool includeCash = true;
  bool includeCashInTrend = false;
  bool allHistory = false;
  bool includeClosed = false;
  final Set<String> excluded = {};
  int? inspected;
  Future<dynamic>? history6m;
  Future<dynamic>? historyAll;

  Future<dynamic> _fetchHistory(int days) => widget.api
      .get('/api/v1/me/portfolio/value-history?days=$days')
      .timeout(const Duration(seconds: 15));

  Future<dynamic>? get _activeHistory => allHistory ? historyAll : history6m;

  void _ensureHistory() {
    if (allHistory) {
      historyAll ??= _fetchHistory(1825);
    } else {
      history6m ??= _fetchHistory(200);
    }
  }

  @override
  void didUpdateWidget(FvPortfolioReport oldWidget) {
    super.didUpdateWidget(oldWidget);
    final switchedOwner = oldWidget.api != widget.api;
    if (switchedOwner ||
        oldWidget.snapshot['checked_at'] != widget.snapshot['checked_at'] ||
        oldWidget.snapshot['ledger_version'] != widget.snapshot['ledger_version']) {
      history6m = null;
      historyAll = null;
      if (switchedOwner) {
        excluded.clear();
        equities = true;
        etfs = true;
        includeCash = true;
        includeCashInTrend = false;
        allHistory = false;
        includeClosed = false;
        inspected = null;
      }
      if (tab == 1) _ensureHistory();
    }
  }

  Map<String, dynamic> get _cashMap => fvMap(widget.snapshot['cash']);

  double? get _cashBalance {
    if (_cashMap['cash_status'] != 'available') return null;
    if (fvText(_cashMap['currency'], missing: 'TWD') != 'TWD') return null;
    return fvChartNumber(_cashMap['cash_balance']);
  }

  static const palette = <Color>[
    Color(0xFF2DBEC4), Color(0xFFAD96D7), Color(0xFF55AEE3),
    Color(0xFFFFB481), Color(0xFFD57C81), Color(0xFF8A9CBC),
    Color(0xFFE1C51D), Color(0xFF90B356), Color(0xFF597B85),
    Color(0xFFC1A56A),
  ];

  String _name(Map<String, dynamic> row) =>
      fvText(row['stock_name'] ?? row['name'], missing:
          fvText(row['symbol'], missing: '未命名'));

  bool _etf(Map<String, dynamic> row) =>
      fvText(row['instrument_kind'], missing: '').toUpperCase().contains('ETF') ||
      RegExp(r'^00\d{2,4}[A-Z]?$').hasMatch(fvText(row['symbol'], missing: '').toUpperCase());

  String _sectorGroup(Map<String, dynamic> row) {
    final explicit = fvText(row['sector_group'], missing: '');
    if (explicit.isNotEmpty) return explicit;
    if (_etf(row)) return 'ETF';
    final code = fvText(row['industry_code'], missing: '').padLeft(2, '0');
    final name = fvText(row['industry_name'], missing: '');
    if (code == '17' || name.contains('金融') || name.contains('保險')) {
      return '金融業';
    }
    if (const {'13', '24', '25', '26', '27', '28', '29', '30', '31', '34', '36'}.contains(code) ||
        const ['半導體', '電子', '電腦', '光電', '通信', '網路', '資訊', '雲端', '軟體']
            .any(name.contains)) {
      return '科技業';
    }
    if (const {'07', '22'}.contains(code) || name.contains('生技') || name.contains('醫療')) {
      return '生技醫療';
    }
    if (const {
          '01', '02', '03', '04', '05', '06', '08', '09', '10', '11', '12',
          '14', '15', '16', '18', '21', '23', '33', '35', '37', '38',
        }.contains(code) ||
        const [
          '水泥', '食品', '塑膠', '紡織', '電機', '電器', '玻璃', '造紙', '鋼鐵',
          '橡膠', '汽車', '建材', '營造', '航運', '觀光', '貿易', '百貨', '化學',
          '油電', '燃氣', '綠能', '環保', '運動', '居家', '農業',
        ].any(name.contains)) {
      return '傳產／工業';
    }
    return '其他';
  }

  static Color _sectorColor(String sector, int fallbackIndex) => switch (sector) {
        '科技業' => const Color(0xFF2DBEC4),
        '金融業' => const Color(0xFFE5A93C),
        'ETF' => const Color(0xFF9C84D6),
        '傳產／工業' => const Color(0xFF55AEE3),
        '生技醫療' => const Color(0xFFD57C81),
        '現金' => const Color(0xFF7CA882),
        '其他' => const Color(0xFF8A9CBC),
        _ => palette[fallbackIndex % palette.length],
      };

  bool _picked(Map<String, dynamic> row) {
    final symbol = fvText(row['symbol'], missing: '');
    if (excluded.contains(symbol)) return false;
    return _etf(row) ? etfs : equities;
  }

  List<Map<String, dynamic>> get positions =>
      fvRows(widget.snapshot['positions']).map(fvMap)
          .where((row) => row['currency'] == 'TWD' &&
              (fvChartNumber(row['shares']) ?? 0) > 0)
          .toList();

  String _amount(double value) => legacy.accountingNumber(value.round());

  Widget _selector() => SegmentedButton<int>(
        key: const Key('portfolio-report-tabs'),
        showSelectedIcon: false,
        style: SegmentedButton.styleFrom(
          selectedBackgroundColor: fvTeal,
          selectedForegroundColor: Colors.white,
          foregroundColor: fvInk,
        ),
        segments: const [
          ButtonSegment(value: 0, label: Text('持股市值占比')),
          ButtonSegment(value: 2, label: Text('產業分類')),
          ButtonSegment(value: 1, label: Text('持股市值走勢')),
        ],
        selected: {tab},
        onSelectionChanged: (values) => setState(() {
          tab = values.first;
          if (tab == 1) _ensureHistory();
          inspected = null;
        }),
      );

  Widget _filters({List<Map<String, dynamic>> historical = const []}) {
    final visible = <String, Map<String, dynamic>>{
      for (final row in positions) fvText(row['symbol']): row,
    };
    if (tab == 1 && includeClosed) {
      for (final row in historical) {
        final symbol = fvText(row['symbol'], missing: '');
        if (symbol.isNotEmpty) visible.putIfAbsent(symbol, () => row);
      }
    }
    return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(spacing: 8, runSpacing: 6, children: [
            FilterChip(
              key: const Key('portfolio-report-equities'),
              label: const Text('個股'),
              selected: equities,
              onSelected: (selected) => setState(() { equities = selected; inspected = null; }),
            ),
            FilterChip(
              key: const Key('portfolio-report-etfs'),
              label: const Text('ETF'),
              selected: etfs,
              onSelected: (selected) => setState(() { etfs = selected; inspected = null; }),
            ),
            if (tab == 0 || tab == 2)
              FilterChip(
                key: const Key('portfolio-report-cash'),
                label: const Text('現金'),
                selected: includeCash,
                onSelected: (selected) => setState(() { includeCash = selected; inspected = null; }),
              ),
            if (tab == 1) ...[
              FilterChip(
                key: const Key('portfolio-report-include-closed'),
                label: const Text('含已出清'),
                selected: includeClosed,
                onSelected: (selected) => setState(() {
                  includeClosed = selected;
                  inspected = null;
                }),
              ),
              FilterChip(
                key: const Key('portfolio-report-trend-cash'),
                label: const Text('含現金部位'),
                selected: includeCashInTrend,
                onSelected: (selected) => setState(() {
                  includeCashInTrend = selected;
                  inspected = null;
                }),
              ),
            ],
            TextButton(
              onPressed: () => setState(() {
                excluded.clear();
                equities = true;
                etfs = true;
                if (tab == 0 || tab == 2) includeCash = true;
                inspected = null;
              }),
              child: const Text('全選'),
            ),
          ]),
          if (visible.isNotEmpty) ...[
            const SizedBox(height: 8),
            const Text('選擇持股', style: TextStyle(color: fvMuted, fontSize: 12)),
            const SizedBox(height: 6),
            Wrap(
              spacing: 7,
              runSpacing: 4,
              children: [
                for (final row in visible.values)
                  FilterChip(
                    key: Key('portfolio-report-symbol-${row['symbol']}'),
                    label: Text(_name(row)),
                    selected: !excluded.contains(fvText(row['symbol'])) && (_etf(row) ? etfs : equities),
                    onSelected: (selected) => setState(() {
                      final symbol = fvText(row['symbol']);
                      if (selected) {
                        excluded.remove(symbol);
                        if (_etf(row)) etfs = true; else equities = true;
                      } else {
                        excluded.add(symbol);
                      }
                      inspected = null;
                    }),
                  ),
              ],
            ),
          ],
        ],
      );
  }

  Widget _allocation() {
    final selected = <_Slice>[];
    final withoutPrices = <String>[];
    for (final row in positions) {
      if (!_picked(row)) continue;
      final value = fvChartNumber(row['market_value']);
      if (row['price_status'] != 'available' || value == null || value < 0) {
        withoutPrices.add(_name(row));
        continue;
      }
      if (value > 0) selected.add(_Slice(_name(row), fvText(row['symbol']), value));
    }
    final cashBalance = _cashBalance;
    final cashIncluded = includeCash && cashBalance != null && cashBalance > 0;
    final negativeCash = includeCash && cashBalance != null && cashBalance < 0;
    if (cashIncluded) {
      selected.add(_Slice('現金', '__CASH__', cashBalance));
    }
    selected.sort((a, b) => b.value.compareTo(a.value));
    final total = selected.fold<double>(0, (sum, item) => sum + item.value);
    final priceDates = positions.where(_picked)
        .where((row) => row['price_status'] == 'available')
        .map((row) => fvText(row['price_date'], missing: ''))
        .where((day) => DateTime.tryParse(day) != null && day.length == 10)
        .toSet().toList()..sort();
    final allSelected = equities && etfs && excluded.isEmpty &&
        positions.every((p) => p['price_status'] == 'available');
    final official = fvRows(widget.snapshot['items']).map(fvMap)
        .where((row) => row['currency'] == 'TWD' &&
            row['aggregate_status'] == 'available').toList();
    final officialValue = official.length == 1
        ? fvChartNumber(official.first['market_value']) : null;
    final officialTotalAsset = widget.snapshot['asset_status'] == 'available'
        ? fvChartNumber(widget.snapshot['total_asset_value']) : null;
    final headline = cashIncluded
        ? (allSelected && officialTotalAsset != null
            ? '總資產（含現金） TWD ${_amount(officialTotalAsset)}'
            : '所選資產（含現金） TWD ${_amount(total)}')
        : (allSelected && officialValue != null
            ? '持股總市值 TWD ${_amount(officialValue)}'
            : '所選已計價市值 TWD ${_amount(total)}');
    final cashNote = cashIncluded
        ? '已計入可用現金部位'
        : (includeCash && cashBalance == 0
            ? '可用現金為 0'
            : (includeCash && cashBalance == null
                ? '尚未設定現金，僅顯示持股占比'
                : '選股加總僅供比較，不包含現金'));
    return Column(
      key: const Key('portfolio-allocation-view'),
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(headline,
          style: const TextStyle(color: fvInk, fontSize: 19, fontWeight: FontWeight.w800)),
        const SizedBox(height: 4),
        Text(priceDates.isEmpty
            ? '沒有可用報價日期 · $cashNote'
            : '報價日 ${priceDates.join('／')} · $cashNote',
          style: const TextStyle(color: fvMuted, fontSize: 11)),
        const SizedBox(height: 14),
        if (selected.isEmpty || total <= 0)
          fvBoundedState('沒有可繪製的持股市值；請選擇持股或檢查報價')
        else
          LayoutBuilder(builder: (context, constraints) {
            final narrow = constraints.maxWidth < 310;
            final pieSize = narrow ? math.min(220.0, constraints.maxWidth) :
                math.min(175.0, constraints.maxWidth * .46);
            final pie = SizedBox(
              width: pieSize, height: pieSize,
              child: Semantics(
                label: cashIncluded
                    ? '所選資產市值圓餅圖，${selected.length} 項'
                    : '所選持股市值圓餅圖，${selected.length} 檔',
                child: CustomPaint(
                  key: const Key('portfolio-allocation-pie'),
                  painter: _AllocationPainter(selected, total, palette),
                ),
              ),
            );
            final legend = Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                for (var i = 0; i < selected.length; i++)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 7),
                    child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Container(width: 10, height: 10,
                        margin: const EdgeInsets.only(top: 4, right: 7),
                        decoration: BoxDecoration(color: palette[i % palette.length],
                          borderRadius: BorderRadius.circular(3))),
                      Expanded(child: Text(
                        '${(selected[i].value / total * 100).toStringAsFixed(1)}%  ${selected[i].name}',
                        softWrap: true, style: const TextStyle(color: fvInk, fontSize: 12))),
                    ]),
                  ),
              ],
            );
            if (narrow) return Column(children: [pie, const SizedBox(height: 12), legend]);
            return Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
              pie, const SizedBox(width: 12), Expanded(child: legend),
            ]);
          }),
        if (negativeCash) ...[
          const SizedBox(height: 12),
          fvBoundedState('現金餘額為負（TWD ${_amount(cashBalance)}），無法繪製於圓餅圖占比'),
        ],
        if (withoutPrices.isNotEmpty) ...[
          const SizedBox(height: 12),
          fvBoundedState('未計價：${withoutPrices.join('、')}；缺價不以 0 填入'),
        ],
        const SizedBox(height: 18),
        _filters(),
      ],
    );
  }

  bool get _unfiltered => includeClosed && equities && etfs && excluded.isEmpty;

  List<_ValuePoint> _series(dynamic raw) {
    final result = fvMap(raw);
    final rows = fvRows(result['points']).map(fvMap).toList();
    final Map<String, bool> currentKinds = {
      for (final row in positions) fvText(row['symbol']): _etf(row),
    };
    final currentSymbols = currentKinds.keys.toSet();
    final Map<String, _ValuePoint> lastByBucket = {};
    for (final row in rows) {
      final date = DateTime.tryParse(fvText(row['date'], missing: ''));
      if (date == null) continue;
      double? market, cost;
      if (_unfiltered) {
        market = row['status'] == 'available'
            ? fvChartNumber(row['market_value']) : null;
        cost = fvChartNumber(row['cost_basis']);
      } else {
        market = 0;
        cost = 0;
        var partial = false;
        var incompleteCost = false;
        for (final item in fvRows(row['positions'])) {
          final holding = fvMap(item);
          final symbol = fvText(holding['symbol'], missing: '');
          if (!includeClosed && !currentSymbols.contains(symbol)) continue;
          final isEtf = currentKinds[symbol] ??
              fvText(holding['instrument_kind'], missing: '') == 'ETF';
          if (excluded.contains(symbol) || (isEtf ? !etfs : !equities)) continue;
          final value = fvChartNumber(holding['market_value']);
          final basis = fvChartNumber(holding['cost_basis']);
          if (basis == null) {
            incompleteCost = true;
          } else {
            cost = cost! + basis;
          }
          if (holding['status'] != 'available' || value == null) {
            partial = true;
          } else {
            market = market! + value;
          }
        }
        if (partial || incompleteCost) market = null;
        if (incompleteCost) cost = null;
      }
      final cash = row['cash_status'] == 'available'
          ? fvChartNumber(row['cash_balance']) : null;
      final point = _ValuePoint(date, market, cost, cash);
      final String bucketKey;
      if (!allHistory) {
        final monday = DateTime(date.year, date.month, date.day - (date.weekday - 1));
        bucketKey = '${monday.year}-${monday.month.toString().padLeft(2, '0')}-${monday.day.toString().padLeft(2, '0')}';
      } else {
        bucketKey = '${date.year}-${date.month.toString().padLeft(2, '0')}';
      }
      final existing = lastByBucket[bucketKey];
      // Use the latest *actual* snapshot of each bucket, never an interpolated point.
      if (existing == null || !date.isBefore(existing.date)) {
        lastByBucket[bucketKey] = point;
      }
    }
    final points = lastByBucket.values.toList()..sort((a, b) => a.date.compareTo(b.date));
    final cutoff = DateTime.now().subtract(const Duration(days: 183));
    return allHistory ? points : points.where((p) => !p.date.isBefore(cutoff)).toList();
  }

  Widget _trend(dynamic historyData) {
    final result = fvMap(historyData);
    final points = _series(result);
    final weekly = !allHistory;
    final historicalSymbols = <String, Map<String, dynamic>>{};
    for (final saved in fvRows(result['points'])) {
      for (final holding in fvRows(fvMap(saved)['positions'])) {
        final item = fvMap(holding);
        final symbol = fvText(item['symbol'], missing: '');
        if (symbol.isEmpty) continue;
        historicalSymbols[symbol] = <String, dynamic>{
          'symbol': symbol,
          'stock_name': fvText(item['name'], missing: symbol),
          'instrument_kind': fvText(item['instrument_kind'], missing: 'EQUITY'),
        };
      }
    }
    final valid = includeCashInTrend
        ? points.where((p) => p.totalWithCash != null && p.cost != null).toList()
        : points.where((p) => p.market != null && p.cost != null).toList();
    final inspectedPoint = inspected != null && inspected! < points.length
        ? points[inspected!] : (points.isNotEmpty ? points.last : null);
    final unit = allHistory ? '月份' : '週次';
    final inspectedDateLabel = inspectedPoint == null
        ? ''
        : (weekly
            ? '${inspectedPoint.date.year}/${inspectedPoint.date.month.toString().padLeft(2, '0')}/${inspectedPoint.date.day.toString().padLeft(2, '0')}'
            : '${inspectedPoint.date.year}/${inspectedPoint.date.month.toString().padLeft(2, '0')}');
    return Column(
      key: const Key('portfolio-value-trend-view'),
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          includeCashInTrend ? '總資產（含現金）與投入成本的變化' : '持股市值與投入成本的變化',
          style: const TextStyle(color: fvInk, fontSize: 18, fontWeight: FontWeight.w800),
        ),
        const SizedBox(height: 8),
        Wrap(spacing: 6, runSpacing: 4, crossAxisAlignment: WrapCrossAlignment.center, children: [
          ChoiceChip(
            key: const Key('portfolio-trend-range-6m'),
            label: const Text('近半年（每週）'),
            selected: !allHistory,
            onSelected: (_) => setState(() {
              allHistory = false;
              _ensureHistory();
              inspected = null;
            }),
          ),
          ChoiceChip(
            key: const Key('portfolio-trend-range-all'),
            label: const Text('已存歷史（每月）'),
            selected: allHistory,
            onSelected: (_) => setState(() {
              allHistory = true;
              _ensureHistory();
              inspected = null;
            }),
          ),
        ]),
        const SizedBox(height: 6),
        Text(
          weekly
              ? '每週取最後一筆實際估值；市值變動包含加碼、減碼與價格波動'
              : '每月取最後一筆實際估值；市值變動包含加碼、減碼與價格波動',
          style: const TextStyle(color: fvMuted, fontSize: 11),
        ),
        const SizedBox(height: 12),
        if (valid.length < 2)
          fvBoundedState(
            includeCashInTrend
                ? '目前僅有 ${valid.length} 個含現金紀錄的可比$unit；累積至少兩期正式估值後顯示走勢，不補造歷史價格'
                : '目前僅有 ${valid.length} 個可比$unit；累積至少兩期正式估值後顯示走勢，不補造歷史價格',
          )
        else ...[
          SizedBox(height: 236, width: double.infinity,
            child: LayoutBuilder(builder: (context, size) => GestureDetector(
              behavior: HitTestBehavior.opaque,
              onTapDown: (tap) => setState(() {
                final width = math.max(1.0, size.maxWidth - 55);
                final fraction = ((tap.localPosition.dx - 47) / width).clamp(0.0, 1.0);
                final start = points.first.date.millisecondsSinceEpoch;
                final duration = points.last.date.millisecondsSinceEpoch - start;
                final target = start + fraction * duration;
                var closest = 0;
                for (var i = 1; i < points.length; i++) {
                  if ((points[i].date.millisecondsSinceEpoch - target).abs() <
                      (points[closest].date.millisecondsSinceEpoch - target).abs()) {
                    closest = i;
                  }
                }
                inspected = closest;
              }),
              child: CustomPaint(
                key: const Key('portfolio-value-trend-chart'),
                painter: _ValueTrendPainter(
                  points,
                  inspected,
                  includeCash: includeCashInTrend,
                  weekly: weekly,
                  maxGapDays: weekly ? 16 : 48,
                ),
              ),
            )),
          ),
          const SizedBox(height: 8),
          Wrap(spacing: 18, runSpacing: 6, children: [
            _TrendLegend(
              color: const Color(0xFF2DBEC4),
              label: includeCashInTrend ? '總資產（含現金）' : '持股市值',
            ),
            const _TrendLegend(color: Color(0xFFFFAD78), label: '持有成本'),
            if (includeCashInTrend)
              const _TrendLegend(color: _ValueTrendPainter.cashColor, label: '現金部位'),
          ]),
          if (inspectedPoint != null &&
              inspectedPoint.cost != null &&
              (includeCashInTrend
                  ? inspectedPoint.totalWithCash != null
                  : inspectedPoint.market != null)) ...[
            const SizedBox(height: 12),
            Text(
              includeCashInTrend
                  ? '$inspectedDateLabel  總資產 ${_amount(inspectedPoint.totalWithCash!)} · 持股 ${_amount(inspectedPoint.market!)} · 現金 ${_amount(inspectedPoint.cash!)} · 成本 ${_amount(inspectedPoint.cost!)}'
                  : '$inspectedDateLabel  市值 ${_amount(inspectedPoint.market!)} · 成本 ${_amount(inspectedPoint.cost!)}',
              style: const TextStyle(color: fvInk, fontWeight: FontWeight.w700, fontSize: 12),
            ),
          ],
        ],
        if (result['truncated'] == true)
          fvBoundedState('歷史資料超過單次查詢上限，僅顯示已讀取部分'),
        if (includeCashInTrend && points.any((p) => p.cash == null))
          const Padding(
            padding: EdgeInsets.only(top: 8),
            child: Text(
              '部分估值日缺少現金紀錄，圖上保留斷點',
              style: TextStyle(color: fvMuted, fontSize: 11),
            ),
          ),
        if (result['status'] == 'partial')
          const Padding(padding: EdgeInsets.only(top: 8),
            child: Text('部分估值日缺少完整報價，圖上保留斷點',
              style: TextStyle(color: fvMuted, fontSize: 11))),
        const SizedBox(height: 18),
        _filters(historical: historicalSymbols.values.toList()),
      ],
    );
  }

  Widget _sectorAllocation() {
    final totalsBySector = <String, double>{};
    final membersBySector = <String, List<String>>{};
    final withoutPrices = <String>[];
    for (final row in positions) {
      if (!_picked(row)) continue;
      final value = fvChartNumber(row['market_value']);
      if (row['price_status'] != 'available' || value == null || value < 0) {
        withoutPrices.add(_name(row));
        continue;
      }
      if (value > 0) {
        final sector = _sectorGroup(row);
        totalsBySector[sector] = (totalsBySector[sector] ?? 0.0) + value;
        membersBySector.putIfAbsent(sector, () => <String>[]).add(_name(row));
      }
    }
    final cashBalance = _cashBalance;
    final cashIncluded = includeCash && cashBalance != null && cashBalance > 0;
    final negativeCash = includeCash && cashBalance != null && cashBalance < 0;
    if (cashIncluded) {
      totalsBySector['現金'] = cashBalance;
    }

    final slices = <_Slice>[
      for (final entry in totalsBySector.entries)
        _Slice(entry.key, entry.key, entry.value),
    ]..sort((a, b) => b.value.compareTo(a.value));

    final colors = <Color>[
      for (var i = 0; i < slices.length; i++) _sectorColor(slices[i].name, i),
    ];
    final total = slices.fold<double>(0, (sum, item) => sum + item.value);
    final priceDates = positions
        .where(_picked)
        .where((row) => row['price_status'] == 'available')
        .map((row) => fvText(row['price_date'], missing: ''))
        .where((day) => DateTime.tryParse(day) != null && day.length == 10)
        .toSet()
        .toList()
      ..sort();
    final cashNote = cashIncluded
        ? '已計入可用現金部位'
        : (includeCash && cashBalance == 0
            ? '可用現金為 0'
            : (includeCash && cashBalance == null
                ? '尚未設定現金，僅顯示持股產業占比'
                : '僅顯示持股產業占比，不包含現金'));

    return Column(
      key: const Key('portfolio-sector-allocation-view'),
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          cashIncluded
              ? '產業配置（含現金） TWD ${_amount(total)}'
              : '產業配置 TWD ${_amount(total)}',
          style: const TextStyle(color: fvInk, fontSize: 19, fontWeight: FontWeight.w800),
        ),
        const SizedBox(height: 4),
        Text(
          priceDates.isEmpty
              ? '大類歸納：科技業／金融業／ETF／生技醫療／傳產／其他 · $cashNote'
              : '報價日 ${priceDates.join('／')} · $cashNote',
          style: const TextStyle(color: fvMuted, fontSize: 11),
        ),
        const SizedBox(height: 14),
        if (slices.isEmpty || total <= 0)
          fvBoundedState('沒有可繪製的產業配置資料；請選擇持股或檢查報價')
        else
          LayoutBuilder(builder: (context, constraints) {
            final narrow = constraints.maxWidth < 310;
            final pieSize = narrow
                ? math.min(220.0, constraints.maxWidth)
                : math.min(175.0, constraints.maxWidth * .46);
            final pie = SizedBox(
              width: pieSize,
              height: pieSize,
              child: Semantics(
                label: '持股產業分類占比圓餅圖，${slices.length} 類',
                child: CustomPaint(
                  key: const Key('portfolio-sector-allocation-pie'),
                  painter: _AllocationPainter(slices, total, colors),
                ),
              ),
            );
            final legend = Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                for (var i = 0; i < slices.length; i++) ...[
                  Padding(
                    padding: const EdgeInsets.only(bottom: 9),
                    child: Row(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Container(
                          width: 10,
                          height: 10,
                          margin: const EdgeInsets.only(top: 4, right: 7),
                          decoration: BoxDecoration(
                            color: colors[i],
                            borderRadius: BorderRadius.circular(3),
                          ),
                        ),
                        Expanded(
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                '${(slices[i].value / total * 100).toStringAsFixed(1)}%  ${slices[i].name}'
                                '${membersBySector[slices[i].name] != null ? '（${membersBySector[slices[i].name]!.length} 檔）' : ''}',
                                softWrap: true,
                                style: const TextStyle(
                                  color: fvInk,
                                  fontSize: 12.5,
                                  fontWeight: FontWeight.w700,
                                ),
                              ),
                              Text(
                                membersBySector[slices[i].name] != null
                                    ? 'TWD ${_amount(slices[i].value)} · ${membersBySector[slices[i].name]!.join('、')}'
                                    : 'TWD ${_amount(slices[i].value)}',
                                softWrap: true,
                                style: const TextStyle(color: fvMuted, fontSize: 10.5),
                              ),
                            ],
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
              ],
            );
            if (narrow) return Column(children: [pie, const SizedBox(height: 12), legend]);
            return Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                pie,
                const SizedBox(width: 12),
                Expanded(child: legend),
              ],
            );
          }),
        if (negativeCash) ...[
          const SizedBox(height: 12),
          fvBoundedState('現金餘額為負（TWD ${_amount(cashBalance)}），無法繪製於圓餅圖占比'),
        ],
        if (withoutPrices.isNotEmpty) ...[
          const SizedBox(height: 12),
          fvBoundedState('未計價：${withoutPrices.join('、')}；缺價不以 0 填入'),
        ],
        const SizedBox(height: 18),
        _filters(),
      ],
    );
  }

  @override
  Widget build(BuildContext context) => Material(
        type: MaterialType.transparency,
        child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          _selector(),
          const SizedBox(height: 15),
          if (tab == 0)
            _allocation()
          else if (tab == 2)
            _sectorAllocation()
          else
            FutureBuilder<dynamic>(
              future: _activeHistory,
              builder: (context, result) {
                if (result.connectionState != ConnectionState.done) {
                  return fvBoundedState('讀取已保存的歷史市值資料中');
                }
                if (result.hasError) return fvBoundedState('歷史估值讀取失敗，請重新整理');
                return _trend(result.data);
              },
            ),
        ],
      ),
      );
}

class _Slice {
  const _Slice(this.name, this.symbol, this.value);
  final String name;
  final String symbol;
  final double value;
}

class _AllocationPainter extends CustomPainter {
  const _AllocationPainter(this.slices, this.total, this.colors);
  final List<_Slice> slices;
  final double total;
  final List<Color> colors;

  @override
  void paint(Canvas canvas, Size size) {
    final center = Offset(size.width / 2, size.height / 2);
    final radius = math.min(size.width, size.height) / 2;
    final rect = Rect.fromCircle(center: center, radius: radius);
    var start = -math.pi / 2;
    for (var i = 0; i < slices.length; i++) {
      final sweep = 2 * math.pi * slices[i].value / total;
      canvas.drawArc(rect, start, sweep, true, Paint()..color = colors[i % colors.length]);
      start += sweep;
    }
  }

  @override
  bool shouldRepaint(covariant _AllocationPainter old) =>
      old.total != total || old.slices != slices;
}

class _ValuePoint {
  const _ValuePoint(this.date, this.market, this.cost, [this.cash]);
  final DateTime date;
  final double? market;
  final double? cost;
  final double? cash;

  double? get totalWithCash =>
      (market != null && cash != null) ? market! + cash! : null;
}

class _TrendLegend extends StatelessWidget {
  const _TrendLegend({required this.color, required this.label});
  final Color color;
  final String label;

  @override
  Widget build(BuildContext context) => Row(mainAxisSize: MainAxisSize.min, children: [
    Container(width: 10, height: 10,
      decoration: BoxDecoration(color: color, borderRadius: BorderRadius.circular(2))),
    const SizedBox(width: 5),
    Text(label, style: const TextStyle(color: fvMuted, fontSize: 12)),
  ]);
}

class _ValueTrendPainter extends CustomPainter {
  const _ValueTrendPainter(
    this.points,
    this.inspected, {
    this.includeCash = false,
    this.weekly = false,
    this.maxGapDays = 48,
  });
  final List<_ValuePoint> points;
  final int? inspected;
  final bool includeCash;
  final bool weekly;
  final int maxGapDays;

  static const valueColor = Color(0xFF2DBEC4);
  static const costColor = Color(0xFFFFAD78);
  static const cashColor = Color(0xFF6B8E78);

  void _label(Canvas canvas, String label, Offset point,
      {Color color = fvMuted}) {
    final span = TextSpan(text: label, style: TextStyle(fontSize: 10, color: color));
    final tp = TextPainter(text: span, textDirection: TextDirection.ltr)..layout();
    tp.paint(canvas, point);
  }

  @override
  void paint(Canvas canvas, Size size) {
    if (points.length < 2) return;
    const left = 47.0, right = 8.0, top = 13.0, bottom = 29.0;
    final height = size.height - top - bottom, width = size.width - left - right;
    if (height <= 0 || width <= 0) return;
    final values = <double>[];
    for (final point in points) {
      if (includeCash) {
        if (point.totalWithCash != null) values.add(point.totalWithCash!);
        if (point.cash != null) values.add(point.cash!);
      } else {
        if (point.market != null) values.add(point.market!);
      }
      if (point.cost != null) values.add(point.cost!);
    }
    if (values.isEmpty) return;
    var minValue = values.reduce(math.min);
    var maxValue = values.reduce(math.max);
    final delta = math.max(1.0, maxValue - minValue);
    minValue = math.max(0, minValue - delta * .10);
    maxValue += delta * .10;
    final span = math.max(1.0, maxValue - minValue);
    final first = points.first.date.millisecondsSinceEpoch.toDouble();
    final dateSpan = math.max(1.0,
        points.last.date.millisecondsSinceEpoch.toDouble() - first);
    double x(_ValuePoint p) => left +
        (p.date.millisecondsSinceEpoch - first) / dateSpan * width;
    double y(double value) => top + (maxValue - value) / span * height;
    for (var i = 0; i <= 4; i++) {
      final amount = minValue + (maxValue - minValue) * (4 - i) / 4;
      final gy = top + height * i / 4;
      canvas.drawLine(Offset(left, gy), Offset(size.width - right, gy),
          Paint()..color = fvSoft..strokeWidth = 1);
      _label(canvas, '${(amount / 10000).toStringAsFixed(0)}萬', Offset(0, gy - 7));
    }
    for (final point in [points.first, points[points.length ~/ 2], points.last]) {
      _label(
        canvas,
        weekly
            ? '${point.date.month}/${point.date.day}'
            : '${point.date.year % 100}/${point.date.month}',
        Offset(x(point) - 13, size.height - 18),
      );
    }
    void drawLine(double? Function(_ValuePoint) field, Color color) {
      Path path = Path();
      var active = false;
      DateTime? previous;
      for (final point in points) {
        final value = field(point);
        // A missing observation or an absent intervening bucket is a gap.
        if (value == null || previous != null &&
            point.date.difference(previous).inDays > maxGapDays) {
          if (active) canvas.drawPath(path, Paint()
            ..color = color..style = PaintingStyle.stroke
            ..strokeWidth = 2.5..strokeCap = StrokeCap.round);
          path = Path();
          active = false;
        }
        if (value != null) {
          if (!active) {
            path.moveTo(x(point), y(value));
            active = true;
          } else {
            path.lineTo(x(point), y(value));
          }
          canvas.drawCircle(Offset(x(point), y(value)), 2.5, Paint()..color = color);
        }
        previous = point.date;
      }
      if (active) canvas.drawPath(path, Paint()
        ..color = color..style = PaintingStyle.stroke
        ..strokeWidth = 2.5..strokeCap = StrokeCap.round);
    }
    if (includeCash) {
      drawLine((p) => p.totalWithCash, valueColor);
      drawLine((p) => p.cost, costColor);
      drawLine((p) => p.cash, cashColor);
    } else {
      drawLine((p) => p.market, valueColor);
      drawLine((p) => p.cost, costColor);
    }
    if (inspected != null && inspected! >= 0 && inspected! < points.length) {
      final px = x(points[inspected!]);
      canvas.drawLine(Offset(px, top), Offset(px, size.height - bottom),
          Paint()..color = fvMuted..strokeWidth = .8);
    }
  }

  @override
  bool shouldRepaint(covariant _ValueTrendPainter old) =>
      old.points != points ||
      old.inspected != inspected ||
      old.includeCash != includeCash ||
      old.weekly != weekly ||
      old.maxGapDays != maxGapDays;
}
