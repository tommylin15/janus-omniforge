import 'dart:math' as math;

import 'package:flutter/material.dart';

import 'final_visual_common.dart';
import 'main.dart' as legacy;

const fvGain = Color(0xFFD45252);
const fvLoss = Color(0xFF2E8B70);
const fvBlue = Color(0xFF2F6FB3);

double? fvChartNumber(Object? value) {
  if (value == null) return null;
  if (value is num) {
    final number = value.toDouble();
    return number.isFinite ? number : null;
  }
  var text = value.toString().replaceAll(',', '').trim();
  var negative = false;
  if (text.startsWith('(') && text.endsWith(')')) {
    negative = true;
    text = text.substring(1, text.length - 1);
  }
  final number = double.tryParse(text);
  if (number == null || !number.isFinite) return null;
  return negative ? -number : number;
}

class FvKlineChart extends StatelessWidget {
  const FvKlineChart({
    required this.rows,
    this.maxPoints = 40,
    this.chartHeight,
    this.candlesticks = true,
    this.showKd = false,
    super.key,
  });

  final List<dynamic> rows;
  final int maxPoints;
  final double? chartHeight;
  final bool candlesticks;
  final bool showKd;

  @override
  Widget build(BuildContext context) {
    final candles = <_Candle>[];
    for (final item in rows) {
      final row = fvMap(item);
      final day = DateTime.tryParse(fvText(row['trade_date'], missing: ''));
      final close = fvChartNumber(row['close']);
      final open = candlesticks ? fvChartNumber(row['open']) : close;
      final high = candlesticks ? fvChartNumber(row['high']) : close;
      final low = candlesticks ? fvChartNumber(row['low']) : close;
      final volume = fvChartNumber(row['volume_shares']);
      if (day != null &&
          open != null &&
          high != null &&
          low != null &&
          close != null &&
          high >= low) {
        candles.add(_Candle(day, open, high, low, close, volume));
      }
    }
    candles.sort((a, b) => a.day.compareTo(b.day));
    final allKd = showKd ? _calculateKd(candles) : const <_KdPoint>[];
    final window = maxPoints.clamp(1, 264);
    final visible = candles.length > window
        ? candles.sublist(candles.length - window)
        : candles;
    final visibleKd = (showKd && allKd.length >= visible.length)
        ? allKd.sublist(allKd.length - visible.length)
        : const <_KdPoint>[];
    if (visible.isEmpty) return fvBoundedState('K 線資料不足，無法繪製');

    final hasVolume =
        visible.any((item) => item.volume != null && item.volume! > 0);
    final latest = visible.last;
    return fvPanel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  candlesticks ? 'K 線／OHLCV' : '收盤價／成交量',
                  style: const TextStyle(
                    color: fvInk,
                    fontWeight: FontWeight.w800,
                  ),
                ),
              ),
              Text(
                '近 ${visible.length} 日',
                style: const TextStyle(color: fvMuted, fontSize: 11),
              ),
            ],
          ),
          const SizedBox(height: 4),
          Text(
            '最新 ${latest.day.toIso8601String().substring(0, 10)} · C ${legacy.accountingNumber(latest.close, decimals: 2)}',
            style: const TextStyle(color: fvMuted, fontSize: 11),
          ),
          const SizedBox(height: 5),
          const Text('顯示官方原始日價量，未進行除權息還原；不是含股利報酬。',
              style: TextStyle(color: fvMuted, fontSize: 11)),
          Text('價格：元／股 · 成交量：股 · 來源 ${rows.map(fvMap).map((r) => r['source_id']).whereType<String>().toSet().join('、')}',
            style: const TextStyle(color: fvMuted, fontSize: 11)),
          const SizedBox(height: 10),
          SizedBox(
            height: chartHeight ?? (hasVolume ? (showKd ? 295 : 240) : (showKd ? 250 : 195)),
            width: double.infinity,
            child: CustomPaint(
              key: const Key('fv-kline-chart'),
              painter: _CandlestickPainter(
                visible,
                hasVolume: hasVolume,
                candlesticks: candlesticks,
                showKd: showKd,
                kdPoints: visibleKd,
                gaps: rows.map(fvMap).where((row) => fvChartNumber(row['close']) == null)
                  .map((row) => DateTime.tryParse(fvText(row['trade_date'], missing: '')))
                  .whereType<DateTime>().toList(),
              ),
            ),
          ),
          const SizedBox(height: 6),
          Wrap(
            spacing: 12,
            runSpacing: 4,
            children: [
              const _LegendDot(color: fvGain, label: '上漲'),
              const _LegendDot(color: fvLoss, label: '下跌'),
              if (showKd && visibleKd.isNotEmpty) ...[
                Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    const _LegendDot(color: Color(0xFFE65100), label: 'K(9,3)'),
                    const SizedBox(width: 4),
                    Text(
                      visibleKd.last.k.toStringAsFixed(1),
                      style: const TextStyle(
                        color: Color(0xFFE65100),
                        fontSize: 11,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                  ],
                ),
                Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    const _LegendDot(color: Color(0xFF1565C0), label: 'D(9,3)'),
                    const SizedBox(width: 4),
                    Text(
                      visibleKd.last.d.toStringAsFixed(1),
                      style: const TextStyle(
                        color: Color(0xFF1565C0),
                        fontSize: 11,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                  ],
                ),
              ],
              if (!hasVolume)
                const Text(
                  '成交量資料不足',
                  style: TextStyle(color: fvMuted, fontSize: 11),
                ),
            ],
          ),
        ],
      ),
    );
  }
}

class _LegendDot extends StatelessWidget {
  const _LegendDot({required this.color, required this.label});

  final Color color;
  final String label;

  @override
  Widget build(BuildContext context) => Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Container(
            width: 8,
            height: 8,
            decoration: BoxDecoration(color: color, shape: BoxShape.circle),
          ),
          const SizedBox(width: 5),
          Text(label, style: const TextStyle(color: fvMuted, fontSize: 11)),
        ],
      );
}

class _Candle {
  const _Candle(
    this.day,
    this.open,
    this.high,
    this.low,
    this.close,
    this.volume,
  );

  final DateTime day;
  final double open;
  final double high;
  final double low;
  final double close;
  final double? volume;
}

class _KdPoint {
  const _KdPoint(this.k, this.d);
  final double k;
  final double d;
}

List<_KdPoint> _calculateKd(List<_Candle> candles) {
  if (candles.isEmpty) return const <_KdPoint>[];
  final points = <_KdPoint>[];
  var prevK = 50.0;
  var prevD = 50.0;

  for (var i = 0; i < candles.length; i++) {
    final start = math.max(0, i - 8);
    var minLow = candles[start].low;
    var maxHigh = candles[start].high;
    for (var j = start + 1; j <= i; j++) {
      if (candles[j].low < minLow) minLow = candles[j].low;
      if (candles[j].high > maxHigh) maxHigh = candles[j].high;
    }
    final rsv = (maxHigh - minLow).abs() < 1e-6
        ? 50.0
        : ((candles[i].close - minLow) / (maxHigh - minLow) * 100.0).clamp(0.0, 100.0);
    final k = (2.0 / 3.0) * prevK + (1.0 / 3.0) * rsv;
    final d = (2.0 / 3.0) * prevD + (1.0 / 3.0) * k;
    points.add(_KdPoint(k, d));
    prevK = k;
    prevD = d;
  }
  return points;
}

class _CandlestickPainter extends CustomPainter {
  _CandlestickPainter(
    this.candles, {
    required this.hasVolume,
    required this.candlesticks,
    required this.gaps,
    this.showKd = false,
    this.kdPoints = const <_KdPoint>[],
  });

  final List<_Candle> candles;
  final bool hasVolume;
  final bool candlesticks;
  final List<DateTime> gaps;
  final bool showKd;
  final List<_KdPoint> kdPoints;

  @override
  void paint(Canvas canvas, Size size) {
    const left = 8.0;
    const right = 8.0;
    const top = 12.0;
    final volumeHeight = hasVolume ? 36.0 : 0.0;
    final kdHeight = showKd ? 45.0 : 0.0;
    final bottomMargin = 22.0;
    final subSectionGaps = (hasVolume ? 14.0 : 0.0) + (showKd ? 16.0 : 0.0);
    final priceHeight = math.max(60.0, size.height - top - bottomMargin - volumeHeight - kdHeight - subSectionGaps);
    final lows = candles.map((item) => item.low).toList();
    final highs = candles.map((item) => item.high).toList();
    var minPrice = lows.reduce((a, b) => a < b ? a : b);
    var maxPrice = highs.reduce((a, b) => a > b ? a : b);
    if ((maxPrice - minPrice).abs() < 0.000001) {
      maxPrice += 1;
      minPrice -= 1;
    }
    final priceRange = maxPrice - minPrice;
    double priceY(double value) =>
        top + (maxPrice - value) / priceRange * priceHeight;

    final gridPaint = Paint()
      ..color = fvSoft
      ..strokeWidth = 1;
    for (var index = 0; index < 4; index++) {
      final gy = top + priceHeight * index / 3;
      canvas.drawLine(Offset(left, gy), Offset(size.width - right, gy), gridPaint);
    }

    final width = math.max(1.0, size.width - left - right);
    final step = width / candles.length;
    final bodyWidth = math.min(9.0, math.max(3.0, step * .55)).toDouble();
    final maxVolume = hasVolume
        ? candles
            .map((item) => item.volume ?? 0)
            .fold<double>(0, (a, b) => a > b ? a : b)
        : 0.0;
    final volumeTop = top + priceHeight + 14.0;
    final volumeBottom = volumeTop + volumeHeight;
    final kdTop = hasVolume ? (volumeBottom + 16.0) : (top + priceHeight + 14.0);

    final line = Path();
    for (var index = 0; index < candles.length; index++) {
      final candle = candles[index];
      final x = left + step * (index + .5);
      final color = candle.close >= candle.open ? fvGain : fvLoss;
      final wick = Paint()
        ..color = color
        ..strokeWidth = 1.4;
      if (candlesticks) {
        canvas.drawLine(
          Offset(x, priceY(candle.high)),
          Offset(x, priceY(candle.low)),
          wick,
        );
        final openY = priceY(candle.open);
        final closeY = priceY(candle.close);
        final bodyTop = openY < closeY ? openY : closeY;
        final bodyBottom = openY > closeY ? openY : closeY;
        final rect = Rect.fromLTRB(
          x - bodyWidth / 2,
          bodyTop,
          x + bodyWidth / 2,
          bodyTop + 1.5 > bodyBottom ? bodyTop + 1.5 : bodyBottom,
        );
        canvas.drawRect(rect, Paint()..color = color);
      } else {
        final broken = index == 0 || gaps.any((day) => day.isAfter(candles[index - 1].day) && day.isBefore(candle.day));
        if (broken) { line.moveTo(x, priceY(candle.close)); }
        else { line.lineTo(x, priceY(candle.close)); }
      }

      if (hasVolume && maxVolume > 0 && candle.volume != null) {
        final h = volumeHeight * candle.volume! / maxVolume;
        canvas.drawRect(
          Rect.fromLTRB(
            x - bodyWidth / 2,
            volumeTop + volumeHeight - h,
            x + bodyWidth / 2,
            volumeTop + volumeHeight,
          ),
          Paint()..color = color.withValues(alpha: .45),
        );
      }
    }
    if (!candlesticks) {
      canvas.drawPath(line, Paint()..color = fvTeal..strokeWidth = 2.5..style = PaintingStyle.stroke);
    }

    if (showKd && kdPoints.length == candles.length) {
      double kdY(double val) => kdTop + (100.0 - val.clamp(0.0, 100.0)) / 100.0 * kdHeight;
      final refPaint = Paint()
        ..color = fvMuted.withValues(alpha: 0.25)
        ..strokeWidth = 0.8;
      canvas.drawLine(Offset(left, kdY(80)), Offset(size.width - right, kdY(80)), refPaint);
      canvas.drawLine(Offset(left, kdY(20)), Offset(size.width - right, kdY(20)), refPaint);
      _paintLabel(canvas, '80', Offset(left, kdY(80)), alignRight: false);
      _paintLabel(canvas, '20', Offset(left, kdY(20)), alignRight: false);

      final kPath = Path();
      final dPath = Path();
      for (var index = 0; index < candles.length; index++) {
        final x = left + step * (index + 0.5);
        final kd = kdPoints[index];
        final ky = kdY(kd.k);
        final dy = kdY(kd.d);
        if (index == 0) {
          kPath.moveTo(x, ky);
          dPath.moveTo(x, dy);
        } else {
          kPath.lineTo(x, ky);
          dPath.lineTo(x, dy);
        }
      }
      canvas.drawPath(kPath, Paint()..color = const Color(0xFFE65100)..strokeWidth = 1.6..style = PaintingStyle.stroke);
      canvas.drawPath(dPath, Paint()..color = const Color(0xFF1565C0)..strokeWidth = 1.6..style = PaintingStyle.stroke);
    }

    _paintLabel(
      canvas,
      candles.first.day.toIso8601String().substring(5, 10),
      Offset(left, size.height - 14),
    );
    _paintLabel(
      canvas,
      candles.last.day.toIso8601String().substring(5, 10),
      Offset(size.width - right, size.height - 14),
      alignRight: true,
    );
    _paintLabel(
      canvas,
      legacy.accountingNumber(maxPrice, decimals: 2),
      Offset(left, 2),
    );
    _paintLabel(
      canvas,
      legacy.accountingNumber(minPrice, decimals: 2),
      Offset(left, top + priceHeight - 12),
    );
  }

  @override
  bool shouldRepaint(covariant _CandlestickPainter oldDelegate) {
    if (candlesticks != oldDelegate.candlesticks || gaps.toString() != oldDelegate.gaps.toString() ||
        hasVolume != oldDelegate.hasVolume || candles.length != oldDelegate.candles.length ||
        showKd != oldDelegate.showKd || kdPoints.length != oldDelegate.kdPoints.length) {
      return true;
    }
    for (var i = 0; i < candles.length; i++) {
      final a = candles[i];
      final b = oldDelegate.candles[i];
      if (a.day != b.day || a.open != b.open || a.high != b.high ||
          a.low != b.low || a.close != b.close || a.volume != b.volume) {
        return true;
      }
    }
    return false;
  }
}

void _paintLabel(
  Canvas canvas,
  String text,
  Offset anchor, {
  bool center = false,
  bool alignRight = false,
}) {
  final painter = TextPainter(
    text: TextSpan(
      text: text,
      style: const TextStyle(color: fvMuted, fontSize: 9),
    ),
    textDirection: TextDirection.ltr,
  )..layout();
  var dx = anchor.dx;
  if (center) dx -= painter.width / 2;
  if (alignRight) dx -= painter.width;
  painter.paint(canvas, Offset(dx, anchor.dy - painter.height / 2));
}

class FvPeRiverChart extends StatefulWidget {
  const FvPeRiverChart({
    required this.klineRows,
    required this.epsRows,
    this.chartHeight = 280,
    super.key,
  });

  final List<dynamic> klineRows;
  final List<dynamic> epsRows;
  final double chartHeight;

  @override
  State<FvPeRiverChart> createState() => _FvPeRiverChartState();
}

class _FvRiverPoint {
  const _FvRiverPoint({
    required this.day,
    required this.close,
    required this.anchorValue,
    required this.metricValue,
    required this.bands,
  });
  final DateTime day;
  final double close;
  final double anchorValue;
  final double metricValue;
  final List<double> bands; // 6 ascending price boundaries -> 5 soft zones
}

List<(DateTime, double)> _parseDailyCandles(List<dynamic> klineRows) {
  final out = <(DateTime, double)>[];
  for (final raw in klineRows) {
    final map = fvMap(raw);
    final dt = DateTime.tryParse(fvText(map['trade_date'] ?? map['date'], missing: ''));
    final close = fvChartNumber(map['close']);
    if (dt != null && close != null && close > 0) {
      out.add((dt, close));
    }
  }
  out.sort((a, b) => a.$1.compareTo(b.$1));
  return out;
}

/// Downsample daily candles to weekly (last trading day per week, always keeping
/// the latest trading day) so river charts look smooth instead of jagged.
List<(DateTime, double)> _downsampleWeekly(List<(DateTime, double)> daily) {
  if (daily.length <= 28) return daily;
  final out = <(DateTime, double)>[];
  int? lastWeekKey;
  for (final item in daily) {
    final d = item.$1;
    final dayOfYear = d.difference(DateTime(d.year, 1, 1)).inDays;
    final weekKey = d.year * 100 + ((dayOfYear + DateTime(d.year, 1, 1).weekday) ~/ 7);
    if (lastWeekKey == weekKey && out.isNotEmpty) {
      out[out.length - 1] = item;
    } else {
      out.add(item);
      lastWeekKey = weekKey;
    }
  }
  if (out.isNotEmpty && out.last.$1 != daily.last.$1) {
    out.add(daily.last);
  }
  return out;
}

/// Linearly interpolate between sorted fundamental anchors to eliminate harsh
/// vertical step jumps between quarterly/annual filings.
double? _interpolateAnchor(
  List<(DateTime, double)> anchors,
  DateTime target, {
  bool allowBeforeFirst = false,
}) {
  if (anchors.isEmpty) return null;
  if (target.isBefore(anchors.first.$1)) {
    return allowBeforeFirst ? anchors.first.$2 : null;
  }
  if (!target.isBefore(anchors.last.$1)) return anchors.last.$2;
  for (var i = 0; i < anchors.length - 1; i++) {
    final a = anchors[i];
    final b = anchors[i + 1];
    if (!target.isBefore(a.$1) && !target.isAfter(b.$1)) {
      final totalMs = b.$1.difference(a.$1).inMilliseconds;
      if (totalMs <= 0) return b.$2;
      final t = target.difference(a.$1).inMilliseconds / totalMs;
      return a.$2 + (b.$2 - a.$2) * t;
    }
  }
  return anchors.last.$2;
}

DateTime? _quarterPeriodEnd(String period) {
  final m = RegExp(r'^(\d{4})Q([1-4])$').firstMatch(period.trim());
  if (m == null) return null;
  final y = int.parse(m.group(1)!);
  final q = int.parse(m.group(2)!);
  return switch (q) {
    1 => DateTime(y, 3, 31),
    2 => DateTime(y, 6, 30),
    3 => DateTime(y, 9, 30),
    _ => DateTime(y, 12, 31),
  };
}

List<double> _buildSixAscendingSteps(
  List<double> values, {
  required double minStep,
  required List<double> niceSteps,
  List<double>? defaultLevels,
  double? defaultMin,
  double? defaultMax,
}) {
  final sorted = [...values]..sort();
  final p10 = sorted[(sorted.length * 0.1).floor().clamp(0, sorted.length - 1)];
  final p90 = sorted[(sorted.length * 0.9).floor().clamp(0, sorted.length - 1)];
  if (defaultLevels != null &&
      defaultMin != null &&
      defaultMax != null &&
      p10 >= defaultMin &&
      p90 <= defaultMax) {
    return defaultLevels;
  }
  final rawStep = math.max(minStep, (p90 - p10) / 5.0);
  var step = niceSteps.last;
  for (final s in niceSteps) {
    if (s >= rawStep) {
      step = s;
      break;
    }
  }
  final rawBase = ((p10 / step).floor() * step).toDouble();
  final base = math.max(minStep, rawBase);
  return [for (var i = 0; i < 6; i++) double.parse((base + i * step).toStringAsFixed(2))];
}

String _fmtRiverLevel(double v, String suffix, {int? fixedDecimals}) {
  if (fixedDecimals != null) return '${v.toStringAsFixed(fixedDecimals)}$suffix';
  return v % 1 == 0 ? '${v.toInt()}$suffix' : '${v.toStringAsFixed(1)}$suffix';
}

class _FvSmoothRiverView extends StatefulWidget {
  const _FvSmoothRiverView({
    required this.chartKey,
    required this.title,
    required this.points,
    required this.levelLabels,
    required this.summaryBuilder,
    required this.subtitle,
    required this.footerNote,
    required this.chartHeight,
  });

  final Key chartKey;
  final String title;
  final List<_FvRiverPoint> points;
  final List<String> levelLabels; // length 6, bottom (cheapest) to top (most expensive)
  final String Function(_FvRiverPoint p) summaryBuilder;
  final String subtitle;
  final String footerNote;
  final double chartHeight;

  @override
  State<_FvSmoothRiverView> createState() => _FvSmoothRiverViewState();
}

class _FvSmoothRiverViewState extends State<_FvSmoothRiverView> {
  int? highlightedIndex;

  @override
  Widget build(BuildContext context) {
    final pts = widget.points;
    final curIdx = (highlightedIndex ?? (pts.length - 1)).clamp(0, pts.length - 1);
    final current = pts[curIdx];
    final labels = widget.levelLabels;

    String zoneLabel;
    Color zoneColor;
    if (current.close >= current.bands[4]) {
      zoneLabel = current.close > current.bands[5]
          ? '高於 ${labels[5]} · 昂貴區間'
          : '${labels[4]}～${labels[5]} · 昂貴區間';
      zoneColor = const Color(0xFFD45252);
    } else if (current.close >= current.bands[3]) {
      zoneLabel = '${labels[3]}～${labels[4]} · 高估區間';
      zoneColor = const Color(0xFFD8722B);
    } else if (current.close >= current.bands[2]) {
      zoneLabel = '${labels[2]}～${labels[3]} · 合理區間';
      zoneColor = const Color(0xFFB3861B);
    } else if (current.close >= current.bands[1]) {
      zoneLabel = '${labels[1]}～${labels[2]} · 偏低區間';
      zoneColor = const Color(0xFF3E7CB1);
    } else {
      zoneLabel = current.close < current.bands[0]
          ? '低於 ${labels[0]} · 便宜區間'
          : '${labels[0]}～${labels[1]} · 便宜區間';
      zoneColor = const Color(0xFF2F5E9E);
    }

    return fvPanel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  widget.title,
                  style: const TextStyle(color: fvInk, fontWeight: FontWeight.w800),
                ),
              ),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                decoration: BoxDecoration(
                  color: zoneColor.withValues(alpha: 0.13),
                  borderRadius: BorderRadius.circular(6),
                ),
                child: Text(
                  zoneLabel,
                  style: TextStyle(
                    color: zoneColor,
                    fontSize: 11,
                    fontWeight: FontWeight.w700,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 4),
          Text(
            widget.summaryBuilder(current),
            style: const TextStyle(color: fvInk, fontSize: 12, fontWeight: FontWeight.w600),
          ),
          const SizedBox(height: 3),
          Text(
            widget.subtitle,
            style: const TextStyle(color: fvMuted, fontSize: 10.5),
          ),
          const SizedBox(height: 10),
          LayoutBuilder(
            builder: (context, constraints) => GestureDetector(
              onTapDown: (detail) {
                final ratio = ((detail.localPosition.dx - 8) /
                        math.max(1, constraints.maxWidth - 46))
                    .clamp(0.0, 1.0);
                setState(() => highlightedIndex = (ratio * (pts.length - 1)).round());
              },
              onHorizontalDragUpdate: (detail) {
                final ratio = ((detail.localPosition.dx - 8) /
                        math.max(1, constraints.maxWidth - 46))
                    .clamp(0.0, 1.0);
                setState(() => highlightedIndex = (ratio * (pts.length - 1)).round());
              },
              child: SizedBox(
                height: widget.chartHeight,
                width: double.infinity,
                child: CustomPaint(
                  key: widget.chartKey,
                  painter: _SmoothRiverPainter(
                    pts,
                    highlightedIndex: curIdx,
                    levelLabels: labels,
                  ),
                ),
              ),
            ),
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 10,
            runSpacing: 4,
            children: [
              _LegendDot(color: const Color(0xFFF4A298), label: '昂貴 (${labels[4]}–${labels[5]})'),
              _LegendDot(color: const Color(0xFFFAC7A0), label: '高估 (${labels[3]}–${labels[4]})'),
              _LegendDot(color: const Color(0xFFFCE6B4), label: '合理 (${labels[2]}–${labels[3]})'),
              _LegendDot(color: const Color(0xFFA8CBE5), label: '偏低 (${labels[1]}–${labels[2]})'),
              _LegendDot(color: const Color(0xFF8DA7CE), label: '便宜 (${labels[0]}–${labels[1]})'),
              const _LegendDot(color: Color(0xFFD83A3A), label: '收盤價'),
            ],
          ),
          const SizedBox(height: 5),
          Text(
            widget.footerNote,
            style: const TextStyle(color: fvMuted, fontSize: 10, height: 1.35),
          ),
        ],
      ),
    );
  }
}

class _FvPeRiverChartState extends State<FvPeRiverChart> {
  @override
  Widget build(BuildContext context) {
    final epsPoints = <(DateTime, double)>[];
    for (final raw in widget.epsRows) {
      final map = fvMap(raw);
      final dt = DateTime.tryParse(fvText(map['date'] ?? map['fiscal_period_end'], missing: ''));
      final val = fvChartNumber(map['value'] ?? map['eps']);
      if (dt != null && val != null) epsPoints.add((dt, val));
    }
    epsPoints.sort((a, b) => a.$1.compareTo(b.$1));

    if (epsPoints.length < 4) {
      return fvPanel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('本益比估值河流圖 (P/E River)',
                style: TextStyle(color: fvInk, fontWeight: FontWeight.w800)),
            const SizedBox(height: 8),
            fvBoundedState('需要至少 4 季 EPS 才能計算近四季滾動 TTM EPS（目前僅有 ${epsPoints.length} 季）'),
          ],
        ),
      );
    }

    final daily = _parseDailyCandles(widget.klineRows);
    if (daily.length < 2) {
      return fvPanel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('本益比估值河流圖 (P/E River)',
                style: TextStyle(color: fvInk, fontWeight: FontWeight.w800)),
            const SizedBox(height: 8),
            fvBoundedState('價格資料不足，無法繪製本益比河流圖'),
          ],
        ),
      );
    }

    final ttmAnchors = <(DateTime, double)>[];
    for (var i = 3; i < epsPoints.length; i++) {
      final sum4 = epsPoints[i - 3].$2 + epsPoints[i - 2].$2 + epsPoints[i - 1].$2 + epsPoints[i].$2;
      if (sum4 > 0.05) ttmAnchors.add((epsPoints[i].$1, sum4));
    }

    final sampled = _downsampleWeekly(daily);
    final validPes = <double>[];
    final candidates = <(DateTime, double, double, double)>[];
    for (final c in sampled) {
      final ttm = _interpolateAnchor(ttmAnchors, c.$1);
      if (ttm != null && ttm > 0.05) {
        final pe = c.$2 / ttm;
        validPes.add(pe);
        candidates.add((c.$1, c.$2, ttm, pe));
      }
    }

    if (candidates.length < 2 || validPes.isEmpty) {
      return fvPanel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('本益比估值河流圖 (P/E River)',
                style: TextStyle(color: fvInk, fontWeight: FontWeight.w800)),
            const SizedBox(height: 8),
            fvBoundedState('近四季 TTM EPS 均非正數（處於虧損或資料未銜接），本益比河流圖無法計算倍數'),
          ],
        ),
      );
    }

    final multiples = _buildSixAscendingSteps(
      validPes,
      minStep: 2.0,
      niceSteps: const [2.0, 3.0, 4.0, 5.0, 8.0, 10.0, 15.0, 20.0],
      defaultLevels: const [8.0, 12.0, 16.0, 20.0, 24.0, 28.0],
      defaultMin: 8.0,
      defaultMax: 30.0,
    );
    final labels = [for (final m in multiples) _fmtRiverLevel(m, 'x')];
    final riverPoints = [
      for (final c in candidates)
        _FvRiverPoint(
          day: c.$1,
          close: c.$2,
          anchorValue: c.$3,
          metricValue: c.$4,
          bands: [for (final m in multiples) m * c.$3],
        ),
    ];

    return _FvSmoothRiverView(
      chartKey: const Key('fv-pe-river-chart'),
      title: '本益比估值河流圖 (P/E River)',
      points: riverPoints,
      levelLabels: labels,
      summaryBuilder: (cur) =>
          '${cur.day.toIso8601String().substring(0, 10)} · 收盤 ${legacy.accountingNumber(cur.close, decimals: 2)} · TTM EPS ${cur.anchorValue.toStringAsFixed(2)} 元 · 本益比 ${cur.metricValue.toStringAsFixed(1)} 倍',
      subtitle: '倍數帶：${labels.join('、')} · 週線平滑 · 輕觸或拖曳查看各期位置',
      footerNote:
          '資料基準日：股價 ${daily.last.$1.toIso8601String().substring(0, 10)} · 財報 EPS 至 ${epsPoints.last.$1.toIso8601String().substring(0, 10)}（僅供歷史估值區間參考）。',
      chartHeight: widget.chartHeight,
    );
  }
}

/// 股價淨值比估值河流圖 (P/B River)：採用官方季報每股淨值或每日官方 PB 序列平滑繪製。
class FvPbRiverChart extends StatelessWidget {
  const FvPbRiverChart({
    required this.klineRows,
    required this.financialRatios,
    this.pbSeriesRows = const <dynamic>[],
    this.chartHeight = 225,
    super.key,
  });

  final List<dynamic> klineRows;
  final Map<String, dynamic> financialRatios;
  final List<dynamic> pbSeriesRows;
  final double chartHeight;

  @override
  Widget build(BuildContext context) {
    final daily = _parseDailyCandles(klineRows);
    if (daily.length < 2) {
      return fvPanel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('股價淨值比河流圖 (P/B River)',
                style: TextStyle(color: fvInk, fontWeight: FontWeight.w800)),
            const SizedBox(height: 8),
            fvBoundedState('價格資料不足，無法繪製股價淨值比河流圖'),
          ],
        ),
      );
    }

    final bvpsAnchors = <(DateTime, double)>[];
    for (final raw in fvRows(financialRatios['quarters'])) {
      final q = fvMap(raw);
      final dt = _quarterPeriodEnd(fvText(q['period'], missing: ''));
      final bvps = fvChartNumber(q['book_value_per_share']);
      if (dt != null && bvps != null && bvps > 0.05) {
        bvpsAnchors.add((dt, bvps));
      }
    }
    bvpsAnchors.sort((a, b) => a.$1.compareTo(b.$1));

    // Fallback: derive monthly BVPS anchors from official daily PB series if quarterly BVPS is absent.
    if (bvpsAnchors.isEmpty && pbSeriesRows.isNotEmpty) {
      final closeByDay = <String, double>{
        for (final c in daily) c.$1.toIso8601String().substring(0, 10): c.$2,
      };
      final byMonth = <String, (DateTime, double)>{};
      for (final raw in pbSeriesRows) {
        final m = fvMap(raw);
        final dStr = fvText(m['date'], missing: '');
        final dt = DateTime.tryParse(dStr);
        final pb = fvChartNumber(m['value']);
        final close = closeByDay[dStr.length >= 10 ? dStr.substring(0, 10) : dStr];
        if (dt != null && pb != null && pb > 0.05 && close != null && close > 0) {
          byMonth[dStr.substring(0, 7)] = (dt, close / pb);
        }
      }
      bvpsAnchors.addAll(byMonth.values);
      bvpsAnchors.sort((a, b) => a.$1.compareTo(b.$1));
    }

    if (bvpsAnchors.isEmpty) {
      return fvPanel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('股價淨值比河流圖 (P/B River)',
                style: TextStyle(color: fvInk, fontWeight: FontWeight.w800)),
            const SizedBox(height: 8),
            fvBoundedState('每股淨值（BVPS）資料尚未同步，無法繪製淨值比河流圖'),
          ],
        ),
      );
    }

    final sampled = _downsampleWeekly(daily);
    final validPbs = <double>[];
    final candidates = <(DateTime, double, double, double)>[];
    for (final c in sampled) {
      final bvps = _interpolateAnchor(bvpsAnchors, c.$1, allowBeforeFirst: true);
      if (bvps != null && bvps > 0.05) {
        final pb = c.$2 / bvps;
        validPbs.add(pb);
        candidates.add((c.$1, c.$2, bvps, pb));
      }
    }

    if (candidates.length < 2 || validPbs.isEmpty) {
      return fvPanel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('股價淨值比河流圖 (P/B River)',
                style: TextStyle(color: fvInk, fontWeight: FontWeight.w800)),
            const SizedBox(height: 8),
            fvBoundedState('有效淨值比點數不足，無法繪製淨值比河流圖'),
          ],
        ),
      );
    }

    final multiples = _buildSixAscendingSteps(
      validPbs,
      minStep: 0.2,
      niceSteps: const [0.2, 0.3, 0.4, 0.5, 0.8, 1.0, 1.5, 2.0, 3.0, 5.0],
    );
    final labels = [for (final m in multiples) _fmtRiverLevel(m, 'x', fixedDecimals: m < 10 ? 1 : 0)];
    final riverPoints = [
      for (final c in candidates)
        _FvRiverPoint(
          day: c.$1,
          close: c.$2,
          anchorValue: c.$3,
          metricValue: c.$4,
          bands: [for (final m in multiples) m * c.$3],
        ),
    ];

    final latestPeriod = fvText(fvMap(financialRatios['latest'])['period'], missing: '');
    return _FvSmoothRiverView(
      chartKey: const Key('fv-pb-river-chart'),
      title: '股價淨值比河流圖 (P/B River)',
      points: riverPoints,
      levelLabels: labels,
      summaryBuilder: (cur) =>
          '${cur.day.toIso8601String().substring(0, 10)} · 收盤 ${legacy.accountingNumber(cur.close, decimals: 2)} · 淨值 ${cur.anchorValue.toStringAsFixed(2)} 元 · 淨值比 ${cur.metricValue.toStringAsFixed(2)} 倍',
      subtitle: '倍數帶：${labels.join('、')} · 週線平滑 · 輕觸或拖曳查看各期位置',
      footerNote:
          '資料基準日：股價 ${daily.last.$1.toIso8601String().substring(0, 10)} · 淨值 ${latestPeriod.isNotEmpty ? '財報 $latestPeriod' : bvpsAnchors.last.$1.toIso8601String().substring(0, 10)}（僅供歷史估值區間參考）。',
      chartHeight: chartHeight,
    );
  }
}

/// 殖利率估值河流圖 (Dividend Yield River)：高殖利率在下方（便宜）、低殖利率在上方（昂貴）。
class FvYieldRiverChart extends StatelessWidget {
  const FvYieldRiverChart({
    required this.klineRows,
    required this.dividends,
    this.chartHeight = 225,
    super.key,
  });

  final List<dynamic> klineRows;
  final Map<String, dynamic> dividends;
  final double chartHeight;

  @override
  Widget build(BuildContext context) {
    final daily = _parseDailyCandles(klineRows);
    if (daily.length < 2) {
      return fvPanel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('殖利率河流圖 (Yield River)',
                style: TextStyle(color: fvInk, fontWeight: FontWeight.w800)),
            const SizedBox(height: 8),
            fvBoundedState('價格資料不足，無法繪製殖利率河流圖'),
          ],
        ),
      );
    }

    final cashByYear = <int, double>{};
    final cutoff = daily.last.$1;
    for (final raw in fvRows(dividends['history'])) {
      final item = fvMap(raw);
      final exDate = DateTime.tryParse(fvText(item['ex_date'], missing: ''));
      final cash = fvChartNumber(item['cash_dividend_per_share']);
      if (exDate != null && !exDate.isAfter(cutoff) && cash != null && cash > 0) {
        cashByYear[exDate.year] = (cashByYear[exDate.year] ?? 0.0) + cash;
      }
    }
    final divAnchors = <(DateTime, double)>[
      for (final e in cashByYear.entries) (DateTime(e.key, 7, 1), e.value),
    ]..sort((a, b) => a.$1.compareTo(b.$1));

    if (divAnchors.isEmpty) {
      return fvPanel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('殖利率河流圖 (Yield River)',
                style: TextStyle(color: fvInk, fontWeight: FontWeight.w800)),
            const SizedBox(height: 8),
            fvBoundedState('尚無歷史現金股利紀錄，無法繪製殖利率河流圖'),
          ],
        ),
      );
    }

    final sampled = _downsampleWeekly(daily);
    final validYields = <double>[];
    final candidates = <(DateTime, double, double, double)>[];
    for (final c in sampled) {
      final annualCash = _interpolateAnchor(divAnchors, c.$1, allowBeforeFirst: true);
      if (annualCash != null && annualCash > 0.01) {
        final yPct = annualCash / c.$2 * 100.0;
        if (yPct > 0.1 && yPct < 40.0) {
          validYields.add(yPct);
          candidates.add((c.$1, c.$2, annualCash, yPct));
        }
      }
    }

    if (candidates.length < 2 || validYields.isEmpty) {
      return fvPanel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('殖利率河流圖 (Yield River)',
                style: TextStyle(color: fvInk, fontWeight: FontWeight.w800)),
            const SizedBox(height: 8),
            fvBoundedState('有效現金殖利率資料不足，無法繪製殖利率河流圖'),
          ],
        ),
      );
    }

    // Build 6 ascending yield percentages, then reverse to descending so band
    // prices (annualCash / yield) ascend strictly from cheapest (bottom) to most expensive (top).
    final ascYields = _buildSixAscendingSteps(
      validYields,
      minStep: 0.5,
      niceSteps: const [0.5, 1.0, 1.5, 2.0, 3.0],
      defaultLevels: const [2.0, 3.0, 4.0, 5.0, 6.0, 7.0],
      defaultMin: 2.0,
      defaultMax: 7.5,
    );
    final descYields = ascYields.reversed.toList();
    final labels = [for (final yp in descYields) '${yp.toStringAsFixed(1)}%'];
    final riverPoints = [
      for (final c in candidates)
        _FvRiverPoint(
          day: c.$1,
          close: c.$2,
          anchorValue: c.$3,
          metricValue: c.$4,
          bands: [for (final yp in descYields) c.$3 / (yp / 100.0)],
        ),
    ];

    return _FvSmoothRiverView(
      chartKey: const Key('fv-yield-river-chart'),
      title: '殖利率河流圖 (Yield River)',
      points: riverPoints,
      levelLabels: labels,
      summaryBuilder: (cur) =>
          '${cur.day.toIso8601String().substring(0, 10)} · 收盤 ${legacy.accountingNumber(cur.close, decimals: 2)} · 年現金股利 ${cur.anchorValue.toStringAsFixed(2)} 元 · 殖利率 ${cur.metricValue.toStringAsFixed(2)}%',
      subtitle: '殖利率帶：${labels.join('、')} · 週線平滑 · 殖利率越高越接近下方便宜區',
      footerNote:
          '資料基準日：股價 ${daily.last.$1.toIso8601String().substring(0, 10)} · 股利 ${fvText(dividends['as_of_date'])}（依歷年官方現金股利估算，僅供參考）。',
      chartHeight: chartHeight,
    );
  }
}

class _SmoothRiverPainter extends CustomPainter {
  _SmoothRiverPainter(
    this.points, {
    required this.highlightedIndex,
    required this.levelLabels,
  });

  final List<_FvRiverPoint> points;
  final int highlightedIndex;
  final List<String> levelLabels;

  /// Append a monotone-clamped cubic Bezier polyline so curves stay silky
  /// smooth without overshooting peaks or troughs.
  void _appendSmoothCurve(Path path, List<Offset> pts, {required bool moveToFirst}) {
    if (pts.isEmpty) return;
    if (moveToFirst) {
      path.moveTo(pts.first.dx, pts.first.dy);
    } else {
      path.lineTo(pts.first.dx, pts.first.dy);
    }
    if (pts.length == 2) {
      path.lineTo(pts[1].dx, pts[1].dy);
      return;
    }
    for (var i = 0; i < pts.length - 1; i++) {
      final p0 = i > 0 ? pts[i - 1] : pts[i];
      final p1 = pts[i];
      final p2 = pts[i + 1];
      final p3 = i + 2 < pts.length ? pts[i + 2] : pts[i + 1];

      final minY = math.min(p1.dy, p2.dy);
      final maxY = math.max(p1.dy, p2.dy);
      final cp1x = p1.dx + (p2.dx - p0.dx) / 6.0;
      final cp1y = (p1.dy + (p2.dy - p0.dy) / 6.0).clamp(minY, maxY);
      final cp2x = p2.dx - (p3.dx - p1.dx) / 6.0;
      final cp2y = (p2.dy - (p3.dy - p1.dy) / 6.0).clamp(minY, maxY);
      path.cubicTo(cp1x, cp1y, cp2x, cp2y, p2.dx, p2.dy);
    }
  }

  @override
  void paint(Canvas canvas, Size size) {
    if (points.isEmpty) return;
    const left = 8.0;
    const right = 38.0;
    const top = 12.0;
    const bottom = 22.0;
    final chartHeight = math.max(1.0, size.height - top - bottom);
    final chartWidth = math.max(1.0, size.width - left - right);

    var minY = double.infinity;
    var maxY = double.negativeInfinity;
    for (final p in points) {
      if (p.close < minY) minY = p.close;
      if (p.close > maxY) maxY = p.close;
      for (final b in p.bands) {
        if (b < minY) minY = b;
        if (b > maxY) maxY = b;
      }
    }
    if ((maxY - minY).abs() < 1e-6) {
      maxY += 10.0;
      minY = math.max(0.0, minY - 10.0);
    } else {
      final pad = (maxY - minY) * 0.06;
      minY = math.max(0.0, minY - pad);
      maxY += pad;
    }
    final rangeY = maxY - minY;
    double y(double val) => top + (maxY - val) / rangeY * chartHeight;

    final gridPaint = Paint()
      ..color = fvSoft.withValues(alpha: 0.7)
      ..strokeWidth = 0.8;
    for (var i = 0; i < 4; i++) {
      final gy = top + chartHeight * i / 3.0;
      canvas.drawLine(Offset(left, gy), Offset(size.width - right, gy), gridPaint);
    }

    final step = chartWidth / (points.length - 1 == 0 ? 1 : points.length - 1);

    // Soft pastel 5-band river palette (便宜 -> 偏低 -> 合理 -> 高估 -> 昂貴).
    final zoneColors = [
      const Color(0xFF8DA7CE).withValues(alpha: 0.62),
      const Color(0xFFA8CBE5).withValues(alpha: 0.62),
      const Color(0xFFFCE6B4).withValues(alpha: 0.78),
      const Color(0xFFFAC7A0).withValues(alpha: 0.68),
      const Color(0xFFF4A298).withValues(alpha: 0.68),
    ];

    for (var b = 0; b < 5; b++) {
      final topPts = <Offset>[
        for (var i = 0; i < points.length; i++) Offset(left + step * i, y(points[i].bands[b + 1])),
      ];
      final botPts = <Offset>[
        for (var i = points.length - 1; i >= 0; i--) Offset(left + step * i, y(points[i].bands[b])),
      ];
      final path = Path();
      _appendSmoothCurve(path, topPts, moveToFirst: true);
      _appendSmoothCurve(path, botPts, moveToFirst: false);
      path.close();
      canvas.drawPath(
        path,
        Paint()
          ..color = zoneColors[b]
          ..style = PaintingStyle.fill
          ..isAntiAlias = true,
      );
    }

    final sepPaint = Paint()
      ..color = Colors.white.withValues(alpha: 0.45)
      ..strokeWidth = 0.8
      ..style = PaintingStyle.stroke;
    for (var b = 0; b < 6; b++) {
      final bPts = <Offset>[
        for (var i = 0; i < points.length; i++) Offset(left + step * i, y(points[i].bands[b])),
      ];
      if (b > 0 && b < 5) {
        final bPath = Path();
        _appendSmoothCurve(bPath, bPts, moveToFirst: true);
        canvas.drawPath(bPath, sepPaint);
      }
      final lastPy = y(points.last.bands[b]);
      _paintLabel(
        canvas,
        levelLabels[b],
        Offset(size.width - right + 3, (lastPy - 5).clamp(top, top + chartHeight - 10)),
        alignRight: false,
      );
    }

    final closePts = <Offset>[
      for (var i = 0; i < points.length; i++) Offset(left + step * i, y(points[i].close)),
    ];
    final closePath = Path();
    _appendSmoothCurve(closePath, closePts, moveToFirst: true);
    canvas.drawPath(
      closePath,
      Paint()
        ..color = const Color(0xFFD83A3A)
        ..strokeWidth = 2.0
        ..strokeCap = StrokeCap.round
        ..strokeJoin = StrokeJoin.round
        ..style = PaintingStyle.stroke
        ..isAntiAlias = true,
    );

    final hIdx = highlightedIndex.clamp(0, points.length - 1);
    final hx = left + step * hIdx;
    final hy = y(points[hIdx].close);
    canvas.drawLine(
      Offset(hx, top),
      Offset(hx, top + chartHeight),
      Paint()
        ..color = const Color(0xFFD83A3A).withValues(alpha: 0.35)
        ..strokeWidth = 1.0,
    );
    canvas.drawCircle(Offset(hx, hy), 4.5, Paint()..color = const Color(0xFFD83A3A));
    canvas.drawCircle(Offset(hx, hy), 2.3, Paint()..color = Colors.white);

    _paintLabel(canvas, points.first.day.toIso8601String().substring(0, 10), Offset(left, size.height - 12));
    _paintLabel(
      canvas,
      points.last.day.toIso8601String().substring(0, 10),
      Offset(size.width - right, size.height - 12),
      alignRight: true,
    );
    _paintLabel(canvas, legacy.accountingNumber(maxY, decimals: 1), Offset(left, 1));
    _paintLabel(canvas, legacy.accountingNumber(minY, decimals: 1), Offset(left, top + chartHeight - 11));
  }

  @override
  bool shouldRepaint(covariant _SmoothRiverPainter oldDelegate) => true;
}
