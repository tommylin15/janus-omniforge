// 個股頁：週/月 K + 均線、月營收（單月/累計）＋股價、EPS＋股價。
// 只呈現已發布資料；缺值保留為缺口，不補值、不推算。
import 'dart:math' as math;

import 'package:flutter/material.dart';

import 'final_charts.dart' show fvChartNumber;
import 'final_visual_common.dart';

const _maColors = <int, Color>{
  5: Color(0xFF8E24AA),
  20: Color(0xFFE65100),
  60: Color(0xFF1565C0),
  240: Color(0xFFD81B60),
};

class _Bar {
  _Bar(this.day, this.open, this.high, this.low, this.close, this.volume, this.ma);
  final DateTime day;
  final double open, high, low, close;
  final double? volume;
  final Map<int, double?> ma;
}

List<_Bar> _parseBars(List<dynamic> rows) {
  final bars = <_Bar>[];
  for (final item in rows) {
    final row = fvMap(item);
    final day = DateTime.tryParse(fvText(row['date'], missing: ''));
    final o = fvChartNumber(row['open']);
    final h = fvChartNumber(row['high']);
    final l = fvChartNumber(row['low']);
    final c = fvChartNumber(row['close']);
    if (day == null || o == null || h == null || l == null || c == null || h < l) continue;
    bars.add(_Bar(day, o, h, l, c, fvChartNumber(row['volume_shares']), {
      for (final w in _maColors.keys) w: fvChartNumber(row['ma$w']),
    }));
  }
  bars.sort((a, b) => a.day.compareTo(b.day));
  return bars;
}

/// 月底收盤（取 price-series period=month 的 bars），key = yyyy-mm。
Map<String, double> fvMonthlyCloseMap(List<dynamic> monthBars) {
  final out = <String, double>{};
  for (final bar in _parseBars(monthBars)) {
    out[_ym(bar.day)] = bar.close;
  }
  return out;
}

String _ym(DateTime d) => '${d.year}-${d.month.toString().padLeft(2, '0')}';

List<({double k, double d})> _kd(List<_Bar> bars) {
  final out = <({double k, double d})>[];
  var k = 50.0, d = 50.0;
  for (var i = 0; i < bars.length; i++) {
    final from = math.max(0, i - 8);
    var hi = bars[from].high, lo = bars[from].low;
    for (var j = from; j <= i; j++) {
      hi = math.max(hi, bars[j].high);
      lo = math.min(lo, bars[j].low);
    }
    final rsv = hi == lo ? 50.0 : (bars[i].close - lo) / (hi - lo) * 100;
    k = k * 2 / 3 + rsv / 3;
    d = d * 2 / 3 + k / 3;
    out.add((k: k, d: d));
  }
  return out;
}

List<({double? dif, double? dea, double? osc})> _macd(List<_Bar> bars) {
  if (bars.isEmpty) return const [];
  final out = <({double? dif, double? dea, double? osc})>[];
  double? ema12;
  double? ema26;
  double? dea;
  const k12 = 2 / 13;
  const k26 = 2 / 27;
  const k9 = 2 / 10;
  for (var i = 0; i < bars.length; i++) {
    final c = bars[i].close;
    ema12 = ema12 == null ? c : ema12 + k12 * (c - ema12);
    ema26 = ema26 == null ? c : ema26 + k26 * (c - ema26);
    if (i < 25) {
      out.add((dif: null, dea: null, osc: null));
      continue;
    }
    final dif = ema12 - ema26;
    dea = dea == null ? dif : dea + k9 * (dif - dea);
    final osc = 2 * (dif - dea);
    out.add((dif: dif, dea: dea, osc: osc));
  }
  return out;
}

List<double?> _rsi(List<_Bar> bars, int period) {
  final out = List<double?>.filled(bars.length, null);
  if (bars.length <= period) return out;
  var avgGain = 0.0;
  var avgLoss = 0.0;
  for (var i = 1; i <= period; i++) {
    final diff = bars[i].close - bars[i - 1].close;
    if (diff >= 0) {
      avgGain += diff;
    } else {
      avgLoss += -diff;
    }
  }
  avgGain /= period;
  avgLoss /= period;
  out[period] = avgLoss == 0 ? (avgGain == 0 ? 50.0 : 100.0) : 100 - 100 / (1 + avgGain / avgLoss);
  for (var i = period + 1; i < bars.length; i++) {
    final diff = bars[i].close - bars[i - 1].close;
    final gain = diff > 0 ? diff : 0.0;
    final loss = diff < 0 ? -diff : 0.0;
    avgGain = (avgGain * (period - 1) + gain) / period;
    avgLoss = (avgLoss * (period - 1) + loss) / period;
    out[i] = avgLoss == 0 ? (avgGain == 0 ? 50.0 : 100.0) : 100 - 100 / (1 + avgGain / avgLoss);
  }
  return out;
}

/// 日/週/月 K 線＋MA5/20/60/240＋成交量＋技術指標（KD / MACD / RSI）。資料來自 /price-series。
class FvPeriodKChart extends StatelessWidget {
  const FvPeriodKChart({
    required this.payload,
    this.maxBars = 66,
    this.showKd = true,
    this.indicator,
    super.key,
  });

  final Map<String, dynamic> payload;
  final int maxBars;
  final bool showKd;
  final String? indicator;

  @override
  Widget build(BuildContext context) {
    final all = _parseBars(fvRows(payload['bars']));
    if (all.length < 2) {
      return fvBoundedState('K 線資料不足（${fvText(payload['missing_reason'], missing: '無已發布行情')}），不顯示示意圖');
    }
    final activeIndicator = indicator ?? (showKd ? 'kd' : 'none');
    final hasSub = activeIndicator != 'none';
    final start = math.max(0, all.length - maxBars);
    final bars = all.sublist(start);
    final kd = activeIndicator == 'kd' ? _kd(all).sublist(start) : const <({double k, double d})>[];
    final macd = activeIndicator == 'macd'
        ? _macd(all).sublist(start)
        : const <({double? dif, double? dea, double? osc})>[];
    final rsi6 = activeIndicator == 'rsi' ? _rsi(all, 6).sublist(start) : const <double?>[];
    final rsi12 = activeIndicator == 'rsi' ? _rsi(all, 12).sublist(start) : const <double?>[];
    final last = bars.last;
    final prev = bars.length > 1 ? bars[bars.length - 2].close : null;
    final change = prev == null ? null : last.close - prev;
    final period = fvText(payload['period']);
    final unitLabel = const {'day': '日', 'week': '週', 'month': '月'}[period] ?? '';
    final subCaption = switch (activeIndicator) {
      'kd' => ' · K(9) ${kd.last.k.toStringAsFixed(2)} D(9) ${kd.last.d.toStringAsFixed(2)}',
      'macd' => macd.last.dif == null
          ? ' · MACD(12,26,9) 資料不足'
          : ' · DIF ${macd.last.dif!.toStringAsFixed(2)} DEA ${macd.last.dea!.toStringAsFixed(2)} OSC ${macd.last.osc!.toStringAsFixed(2)}',
      'rsi' => ' · RSI6 ${rsi6.last?.toStringAsFixed(1) ?? '—'} RSI12 ${rsi12.last?.toStringAsFixed(1) ?? '—'}',
      _ => '',
    };
    return fvPanel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(
        '開 ${last.open.toStringAsFixed(2)} 高 ${last.high.toStringAsFixed(2)} 低 ${last.low.toStringAsFixed(2)} 收 ${last.close.toStringAsFixed(2)}'
        '${change == null ? '' : ' ${change >= 0 ? '▲' : '▼'}${change.abs().toStringAsFixed(2)} (${(change / prev! * 100).toStringAsFixed(2)}%)'}',
        style: TextStyle(color: change == null ? fvInk : fvSignedColor(change), fontSize: 12, fontWeight: FontWeight.w700),
      ),
      const SizedBox(height: 4),
      Wrap(spacing: 10, children: [
        for (final entry in _maColors.entries)
          Text('${entry.key}MA ${last.ma[entry.key]?.toStringAsFixed(2) ?? '資料不足'}',
              style: TextStyle(color: entry.value, fontSize: 11, fontWeight: FontWeight.w700)),
      ]),
      const SizedBox(height: 6),
      SizedBox(
        height: hasSub ? 340 : 260,
        width: double.infinity,
        child: CustomPaint(
          key: const Key('fv-period-k-chart'),
          painter: _PeriodKPainter(bars, kd, activeIndicator, macd, rsi6, rsi12),
        ),
      ),
      const SizedBox(height: 4),
      Text(
        '成交量 ${last.volume == null ? '—' : '${(last.volume! / 1000).toStringAsFixed(0)} 張'}$subCaption',
        style: const TextStyle(color: fvMuted, fontSize: 11),
      ),
      Text('$unitLabel K · 官方原始價量，未還原除權息；均線不足期數時不畫。來源 ${fvRows(payload['source_ids']).join('、')}',
          style: const TextStyle(color: fvMuted, fontSize: 10)),
    ]));
  }
}

class _PeriodKPainter extends CustomPainter {
  _PeriodKPainter(this.bars, this.kd, this.indicator, this.macd, this.rsi6, this.rsi12);
  final List<_Bar> bars;
  final List<({double k, double d})> kd;
  final String indicator;
  final List<({double? dif, double? dea, double? osc})> macd;
  final List<double?> rsi6;
  final List<double?> rsi12;

  @override
  void paint(Canvas canvas, Size size) {
    const left = 4.0, right = 44.0;
    final width = size.width - left - right;
    final hasSub = indicator != 'none';
    final priceH = size.height * (hasSub ? .55 : .70);
    final volTop = priceH + 10;
    final volH = size.height * (hasSub ? .17 : .24);
    final subTop = volTop + volH + 10;
    final subH = size.height - subTop - 12;
    var hi = bars.first.high, lo = bars.first.low;
    for (final b in bars) {
      hi = math.max(hi, b.high);
      lo = math.min(lo, b.low);
      for (final v in b.ma.values) {
        if (v != null) {
          hi = math.max(hi, v);
          lo = math.min(lo, v);
        }
      }
    }
    if (hi == lo) hi = lo + 1;
    final step = width / bars.length;
    final bodyW = math.max(1.0, step * .6);
    double y(double v) => 4 + (hi - v) / (hi - lo) * (priceH - 8);
    final grid = Paint()..color = fvMuted.withValues(alpha: .15);
    for (var i = 0; i <= 4; i++) {
      final v = lo + (hi - lo) * i / 4;
      canvas.drawLine(Offset(left, y(v)), Offset(left + width, y(v)), grid);
      _label(canvas, v.toStringAsFixed(v >= 100 ? 0 : 1), Offset(size.width - right + 3, y(v)));
    }
    final maxVol = bars.map((b) => b.volume ?? 0).fold<double>(0, math.max);
    for (var i = 0; i < bars.length; i++) {
      final b = bars[i];
      final x = left + step * (i + .5);
      final color = b.close > b.open ? fvGain : b.close < b.open ? fvLoss : fvMuted;
      final p = Paint()..color = color..strokeWidth = 1;
      canvas.drawLine(Offset(x, y(b.high)), Offset(x, y(b.low)), p);
      final top = math.min(y(b.open), y(b.close));
      final bottom = math.max(y(b.open), y(b.close));
      canvas.drawRect(Rect.fromLTRB(x - bodyW / 2, top, x + bodyW / 2, math.max(bottom, top + 1)), p);
      if (maxVol > 0 && b.volume != null) {
        final h = volH * b.volume! / maxVol;
        canvas.drawRect(Rect.fromLTRB(x - bodyW / 2, volTop + volH - h, x + bodyW / 2, volTop + volH),
            Paint()..color = color.withValues(alpha: .8));
      }
    }
    for (final entry in _maColors.entries) {
      final path = Path();
      var started = false;
      for (var i = 0; i < bars.length; i++) {
        final v = bars[i].ma[entry.key];
        if (v == null) {
          started = false;
          continue;
        }
        final pt = Offset(left + step * (i + .5), y(v));
        if (started) {
          path.lineTo(pt.dx, pt.dy);
        } else {
          path.moveTo(pt.dx, pt.dy);
          started = true;
        }
      }
      canvas.drawPath(path, Paint()..color = entry.value..strokeWidth = 1.3..style = PaintingStyle.stroke);
    }
    if (maxVol > 0) _label(canvas, '${(maxVol / 1000).toStringAsFixed(0)}張', Offset(size.width - right + 3, volTop + 4));
    if (indicator == 'kd' && kd.length == bars.length) {
      double ky(double v) => subTop + (100 - v.clamp(0, 100)) / 100 * subH;
      for (final ref in const [20.0, 80.0]) {
        canvas.drawLine(Offset(left, ky(ref)), Offset(left + width, ky(ref)), grid);
        _label(canvas, ref.toStringAsFixed(0), Offset(size.width - right + 3, ky(ref)));
      }
      final kp = Path(), dp = Path();
      for (var i = 0; i < kd.length; i++) {
        final x = left + step * (i + .5);
        if (i == 0) {
          kp.moveTo(x, ky(kd[i].k));
          dp.moveTo(x, ky(kd[i].d));
        } else {
          kp.lineTo(x, ky(kd[i].k));
          dp.lineTo(x, ky(kd[i].d));
        }
      }
      canvas.drawPath(kp, Paint()..color = const Color(0xFF00897B)..strokeWidth = 1.4..style = PaintingStyle.stroke);
      canvas.drawPath(dp, Paint()..color = fvGain..strokeWidth = 1.4..style = PaintingStyle.stroke);
    } else if (indicator == 'macd' && macd.length == bars.length) {
      final vals = <double>[];
      for (final m in macd) {
        if (m.dif != null) vals.add(m.dif!);
        if (m.dea != null) vals.add(m.dea!);
        if (m.osc != null) vals.add(m.osc!);
      }
      if (vals.isNotEmpty) {
        final absMax = math.max(vals.map((v) => v.abs()).reduce(math.max), 0.01);
        double my(double v) => subTop + (absMax - v) / (2 * absMax) * subH;
        canvas.drawLine(Offset(left, my(0)), Offset(left + width, my(0)), grid);
        _label(canvas, absMax.toStringAsFixed(1), Offset(size.width - right + 3, subTop + 4));
        _label(canvas, (-absMax).toStringAsFixed(1), Offset(size.width - right + 3, subTop + subH - 4));
        final difP = Path(), deaP = Path();
        var started = false;
        for (var i = 0; i < macd.length; i++) {
          final m = macd[i];
          final x = left + step * (i + .5);
          if (m.osc != null) {
            final c = m.osc! >= 0 ? fvGain : fvLoss;
            canvas.drawRect(
              Rect.fromLTRB(x - bodyW / 2, math.min(my(m.osc!), my(0)), x + bodyW / 2, math.max(my(m.osc!), my(0))),
              Paint()..color = c.withValues(alpha: .75),
            );
          }
          if (m.dif != null && m.dea != null) {
            if (!started) {
              difP.moveTo(x, my(m.dif!));
              deaP.moveTo(x, my(m.dea!));
              started = true;
            } else {
              difP.lineTo(x, my(m.dif!));
              deaP.lineTo(x, my(m.dea!));
            }
          }
        }
        canvas.drawPath(difP, Paint()..color = const Color(0xFF1565C0)..strokeWidth = 1.3..style = PaintingStyle.stroke);
        canvas.drawPath(deaP, Paint()..color = const Color(0xFFE65100)..strokeWidth = 1.3..style = PaintingStyle.stroke);
      }
    } else if (indicator == 'rsi' && rsi6.length == bars.length) {
      double ry(double v) => subTop + (100 - v.clamp(0, 100)) / 100 * subH;
      for (final ref in const [30.0, 70.0]) {
        canvas.drawLine(Offset(left, ry(ref)), Offset(left + width, ry(ref)), grid);
        _label(canvas, ref.toStringAsFixed(0), Offset(size.width - right + 3, ry(ref)));
      }
      for (final pair in [(rsi6, const Color(0xFF00897B)), (rsi12, const Color(0xFF8E24AA))]) {
        final path = Path();
        var started = false;
        for (var i = 0; i < pair.$1.length; i++) {
          final v = pair.$1[i];
          if (v == null) continue;
          final x = left + step * (i + .5);
          if (!started) {
            path.moveTo(x, ry(v));
            started = true;
          } else {
            path.lineTo(x, ry(v));
          }
        }
        canvas.drawPath(path, Paint()..color = pair.$2..strokeWidth = 1.4..style = PaintingStyle.stroke);
      }
    }
    _label(canvas, bars.first.day.toIso8601String().substring(0, 10), Offset(left, size.height - 5));
    _label(canvas, bars.last.day.toIso8601String().substring(0, 10), Offset(left + width, size.height - 5), alignRight: true);
  }

  @override
  bool shouldRepaint(covariant _PeriodKPainter old) =>
      old.bars != bars || old.kd != kd || old.indicator != indicator || old.macd != macd;
}

void _label(Canvas canvas, String text, Offset anchor, {bool alignRight = false, Color color = fvMuted}) {
  final tp = TextPainter(
    text: TextSpan(text: text, style: TextStyle(color: color, fontSize: 9)),
    textDirection: TextDirection.ltr,
  )..layout();
  tp.paint(canvas, Offset(alignRight ? anchor.dx - tp.width : anchor.dx, anchor.dy - tp.height / 2));
}

/// 柱狀（營收/EPS）＋股價折線，雙 Y 軸。
class _BarLinePainter extends CustomPainter {
  _BarLinePainter(this.labels, this.bars, this.line, this.barColor, this.lineColor);
  final List<String> labels;
  final List<double?> bars;
  final List<double?> line;
  final Color barColor, lineColor;

  @override
  void paint(Canvas canvas, Size size) {
    const left = 40.0, right = 44.0, bottom = 16.0;
    final w = size.width - left - right;
    final h = size.height - bottom - 6;
    final vals = bars.whereType<double>();
    if (vals.isEmpty) return;
    final bMax = math.max(0.0, vals.reduce(math.max));
    final bMin = math.min(0.0, vals.reduce(math.min));
    final span = bMax - bMin == 0 ? 1.0 : bMax - bMin;
    double by(double v) => 6 + (bMax - v) / span * h;
    final grid = Paint()..color = fvMuted.withValues(alpha: .15);
    for (var i = 0; i <= 4; i++) {
      final v = bMin + span * i / 4;
      canvas.drawLine(Offset(left, by(v)), Offset(left + w, by(v)), grid);
      _label(canvas, v.toStringAsFixed(v.abs() >= 100 ? 0 : 2), Offset(left - 3, by(v)), alignRight: true);
    }
    final step = w / bars.length;
    for (var i = 0; i < bars.length; i++) {
      final v = bars[i];
      if (v == null) continue;
      final x = left + step * (i + .5);
      canvas.drawRect(Rect.fromLTRB(x - step * .35, math.min(by(v), by(0)), x + step * .35, math.max(by(v), by(0))),
          Paint()..color = barColor);
    }
    final lv = line.whereType<double>();
    if (lv.length >= 2) {
      final lMax = lv.reduce(math.max), lMin = lv.reduce(math.min);
      final ls = lMax - lMin == 0 ? 1.0 : lMax - lMin;
      double ly(double v) => 6 + (lMax - v) / ls * h;
      final path = Path();
      var started = false;
      for (var i = 0; i < line.length; i++) {
        final v = line[i];
        if (v == null) {
          started = false;
          continue;
        }
        final x = left + step * (i + .5);
        if (started) {
          path.lineTo(x, ly(v));
        } else {
          path.moveTo(x, ly(v));
          started = true;
        }
      }
      canvas.drawPath(path, Paint()..color = lineColor..strokeWidth = 1.4..style = PaintingStyle.stroke);
      for (var i = 0; i <= 4; i++) {
        final v = lMin + ls * i / 4;
        _label(canvas, v.toStringAsFixed(v >= 100 ? 0 : 1), Offset(left + w + 3, ly(v)), color: lineColor);
      }
    }
    String? lastYear;
    for (var i = 0; i < labels.length; i++) {
      final year = labels[i].substring(0, 4);
      if (year != lastYear) {
        _label(canvas, year, Offset(left + step * i, size.height - 6));
        lastYear = year;
      }
    }
  }

  @override
  bool shouldRepaint(covariant _BarLinePainter old) => old.bars != bars || old.line != line;
}

Widget _legend(Color color, String label) => Row(mainAxisSize: MainAxisSize.min, children: [
      Container(width: 10, height: 10, color: color),
      const SizedBox(width: 4),
      Text(label, style: const TextStyle(fontSize: 11, color: fvInk)),
    ]);

Widget _pctCell(double? v) => Text(
      v == null ? '—' : '${v.toStringAsFixed(1)}%',
      textAlign: TextAlign.right,
      style: TextStyle(color: v == null ? fvMuted : fvSignedColor(v), fontSize: 12),
    );

Widget _cell(String text, {bool header = false, TextAlign align = TextAlign.right, Color? color}) => Text(text,
    textAlign: align,
    style: TextStyle(
        color: color ?? (header ? Colors.white : fvInk),
        fontSize: header ? 11 : 12,
        fontWeight: header ? FontWeight.w700 : FontWeight.w500));

Widget _table(List<String> header, List<List<Widget>> rows) => LayoutBuilder(
      builder: (context, constraints) => SingleChildScrollView(
        scrollDirection: Axis.horizontal,
        child: ConstrainedBox(
          constraints: BoxConstraints(minWidth: constraints.maxWidth),
          child: Table(
            defaultColumnWidth: const IntrinsicColumnWidth(),
            children: [
              TableRow(
                decoration: const BoxDecoration(color: Color(0xFF6F7C86)),
                children: [
                  for (final h in header)
                    Padding(padding: const EdgeInsets.symmetric(vertical: 7, horizontal: 6),
                        child: _cell(h, header: true, align: TextAlign.center)),
                ],
              ),
              for (var i = 0; i < rows.length; i++)
                TableRow(
                  decoration: BoxDecoration(color: fvDatedRowColor(i)),
                  children: [
                    for (final c in rows[i]) Padding(padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 6), child: c),
                  ],
                ),
            ],
          ),
        ),
      ),
    );

/// 月營收：單月 / 累計月營收 / 年度走勢，柱狀＋月底股價，表格含年增率、月增率、累計年增率。
class FvRevenueChart extends StatefulWidget {
  const FvRevenueChart({required this.points, required this.monthlyClose, super.key});

  /// visual-series metric=revenue 的 points（單位：千元，date = 月底）。
  final List<dynamic> points;
  final Map<String, double> monthlyClose;

  @override
  State<FvRevenueChart> createState() => _FvRevenueChartState();
}

class _FvRevenueChartState extends State<FvRevenueChart> {
  String mode = 'monthly'; // 'monthly' | 'cumulative' | 'annual'

  @override
  Widget build(BuildContext context) {
    // 千元 → 億元
    final monthly = <String, double>{};
    for (final p in widget.points) {
      final row = fvMap(p);
      final day = DateTime.tryParse(fvText(row['date'], missing: ''));
      final v = fvNumber(row['value']);
      if (day != null && v != null) monthly[_ym(day)] = v / 100000;
    }
    if (monthly.length < 2) return fvBoundedState('月營收資料不足，無法繪圖');
    final keys = monthly.keys.toList()..sort();
    // 累計：同年 1 月起連續加總；中間缺月則該年之後標示缺值，不推算。
    final cum = <String, double?>{};
    for (final k in keys) {
      final year = int.parse(k.substring(0, 4));
      final month = int.parse(k.substring(5));
      var total = 0.0;
      var complete = true;
      for (var m = 1; m <= month; m++) {
        final v = monthly['$year-${m.toString().padLeft(2, '0')}'];
        if (v == null) {
          complete = false;
          break;
        }
        total += v;
      }
      cum[k] = complete ? total : null;
    }
    // 完整 12 個月年度加總
    final byYear = <String, List<double>>{};
    for (final k in keys) {
      byYear.putIfAbsent(k.substring(0, 4), () => []).add(monthly[k]!);
    }
    final completeYears = byYear.entries
        .where((e) => e.value.length == 12)
        .map((e) => e.key)
        .toList()
      ..sort();
    final annualTotals = <String, double>{
      for (final y in completeYears) y: byYear[y]!.reduce((a, b) => a + b),
    };

    final cumulative = mode == 'cumulative';
    final annual = mode == 'annual';
    double? series(String k) => cumulative ? cum[k] : monthly[k];
    String prevYear(String k) => '${int.parse(k.substring(0, 4)) - 1}${k.substring(4)}';
    String prevMonth(String k) {
      final y = int.parse(k.substring(0, 4)), m = int.parse(k.substring(5));
      return m == 1 ? '${y - 1}-12' : '$y-${(m - 1).toString().padLeft(2, '0')}';
    }

    double? growth(double? now, double? old) => now == null || old == null || old == 0 ? null : (now - old) / old.abs() * 100;
    final chartKeys = keys.length > 60 ? keys.sublist(keys.length - 60) : keys;
    final latestYear = keys.last.substring(0, 4);
    final lastYear = '${int.parse(latestYear) - 1}';
    final tableKeys = keys.where((k) => k.startsWith(latestYear)).toList().reversed.toList();
    final latestVal = monthly[keys.last]!;
    final maxAll = keys.map((k) => monthly[k]!).reduce(math.max);
    final windowHigh = keys.length >= 6 && latestVal >= maxAll;

    return fvPanel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      if (windowHigh) ...[
        Container(
          key: const Key('revenue-window-high-banner'),
          width: double.infinity,
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 7),
          decoration: BoxDecoration(
            color: fvLimitUpFill,
            borderRadius: BorderRadius.circular(10),
            border: Border.all(color: fvGain.withValues(alpha: .4)),
          ),
          child: Text(
            '本月營收創近 ${keys.length} 個月新高（${latestVal.toStringAsFixed(2)} 億元）',
            style: const TextStyle(color: fvLimitUpInk, fontSize: 12, fontWeight: FontWeight.w800),
          ),
        ),
        const SizedBox(height: 8),
      ],
      Wrap(spacing: 8, runSpacing: 6, children: [
        ChoiceChip(
          key: const Key('revenue-monthly'),
          label: const Text('單月營收'),
          selected: mode == 'monthly',
          onSelected: (_) => setState(() => mode = 'monthly'),
        ),
        ChoiceChip(
          key: const Key('revenue-cumulative'),
          label: const Text('累計月營收'),
          selected: mode == 'cumulative',
          onSelected: (_) => setState(() => mode = 'cumulative'),
        ),
        ChoiceChip(
          key: const Key('revenue-annual'),
          label: const Text('年度走勢'),
          selected: mode == 'annual',
          onSelected: (_) => setState(() => mode = 'annual'),
        ),
      ]),
      const SizedBox(height: 8),
      if (annual) ...[
        if (completeYears.length < 3)
          fvBoundedState('年度走勢需滿 3 個完整年度（目前 ${completeYears.length} 年），已放寬保存至 5 年持續累積中')
        else ...[
          Wrap(spacing: 14, children: [_legend(const Color(0xFF26A69A), '年營收（億元）')]),
          SizedBox(
            height: 220,
            width: double.infinity,
            child: CustomPaint(
              painter: _BarLinePainter(
                [for (final y in completeYears) '$y-12'],
                [for (final y in completeYears) annualTotals[y]],
                const [],
                const Color(0xFF26A69A),
                const Color(0xFF8D4A1F),
              ),
            ),
          ),
          const SizedBox(height: 8),
          _table(
            const ['年度', '年營收(億)', '年增率(YoY)'],
            [
              for (final y in completeYears.reversed)
                [
                  _cell(y, align: TextAlign.center),
                  _cell(annualTotals[y]!.toStringAsFixed(2)),
                  _pctCell(growth(annualTotals[y], annualTotals['${int.parse(y) - 1}'])),
                ],
            ],
          ),
        ],
      ] else ...[
        Wrap(spacing: 14, children: [_legend(const Color(0xFF4FC3F7), '月營收（億元）'), _legend(const Color(0xFF8D4A1F), '股價（元）')]),
        SizedBox(
          height: 230,
          width: double.infinity,
          child: CustomPaint(painter: _BarLinePainter(
            chartKeys, [for (final k in chartKeys) series(k)], [for (final k in chartKeys) widget.monthlyClose[k]],
            const Color(0xFF4FC3F7), const Color(0xFF8D4A1F))),
        ),
        const SizedBox(height: 8),
        _table(
          ['月', '$latestYear年', '$lastYear年', 'YoY', if (!cumulative) 'MoM', if (!cumulative) '累計YoY'],
          [
            for (final k in tableKeys)
              [
                _cell('${int.parse(k.substring(5))}', align: TextAlign.center),
                _cell(series(k)?.toStringAsFixed(2) ?? '—'),
                _cell(series(prevYear(k))?.toStringAsFixed(2) ?? '—'),
                _pctCell(growth(series(k), series(prevYear(k)))),
                if (!cumulative) _pctCell(growth(monthly[k], monthly[prevMonth(k)])),
                if (!cumulative) _pctCell(growth(cum[k], cum[prevYear(k)])),
              ],
          ],
        ),
      ],
      const SizedBox(height: 4),
      const Text('單位：億元。缺月不補值；累計值遇缺月顯示「—」。股價為月底收盤（未還原）。',
          style: TextStyle(color: fvMuted, fontSize: 10)),
    ]));
  }
}

/// EPS：單季 EPS 柱狀＋季底股價，表格含本益比（季底收盤 ÷ 近四季 EPS 合計）。
class FvEpsChart extends StatelessWidget {
  const FvEpsChart({required this.points, required this.monthlyClose, super.key});

  final List<dynamic> points;
  final Map<String, double> monthlyClose;

  @override
  Widget build(BuildContext context) {
    final eps = <String, double>{}; // key = yyyyQn
    for (final p in points) {
      final row = fvMap(p);
      final day = DateTime.tryParse(fvText(row['date'], missing: ''));
      final v = fvNumber(row['value']);
      if (day != null && v != null) eps['${day.year}Q${(day.month - 1) ~/ 3 + 1}'] = v;
    }
    if (eps.length < 2) return fvBoundedState('單季 EPS 資料不足，無法繪圖');
    final keys = eps.keys.toList()..sort();
    String prevQ(String k, int n) {
      var y = int.parse(k.substring(0, 4)), q = int.parse(k.substring(5));
      for (var i = 0; i < n; i++) {
        q -= 1;
        if (q == 0) {
          q = 4;
          y -= 1;
        }
      }
      return '${y}Q$q';
    }

    String quarterEndYm(String k) {
      final y = k.substring(0, 4), q = int.parse(k.substring(5));
      return '$y-${(q * 3).toString().padLeft(2, '0')}';
    }

    double? ttm(String k) {
      var sum = 0.0;
      for (var i = 0; i < 4; i++) {
        final v = eps[prevQ(k, i)];
        if (v == null) return null;
        sum += v;
      }
      return sum;
    }

    double? pe(String k) {
      final t = ttm(k);
      final price = monthlyClose[quarterEndYm(k)];
      return t == null || t <= 0 || price == null ? null : price / t;
    }

    final chartKeys = keys.length > 24 ? keys.sublist(keys.length - 24) : keys;
    return fvPanel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Wrap(spacing: 14, children: [_legend(fvGain, 'EPS（元）'), _legend(const Color(0xFF546E7A), '股價（元）')]),
      SizedBox(
        height: 230,
        width: double.infinity,
        child: CustomPaint(painter: _BarLinePainter(
          chartKeys, [for (final k in chartKeys) eps[k]],
          [for (final k in chartKeys) monthlyClose[quarterEndYm(k)]], fvGain, const Color(0xFF546E7A))),
      ),
      const SizedBox(height: 8),
      _table(
        ['季度', 'EPS', '近四季EPS', '本益比'],
        [
          for (final k in keys.reversed.take(12))
            [
              _cell(k, align: TextAlign.center),
              _cell(eps[k]!.toStringAsFixed(2), color: fvSignedColor(eps[k])),
              _cell(ttm(k)?.toStringAsFixed(2) ?? '—'),
              _cell(pe(k)?.toStringAsFixed(1) ?? '—'),
            ],
        ],
      ),
      const SizedBox(height: 4),
      const Text('本益比 = 季底收盤 ÷ 近四季 EPS 合計；缺任一季或 EPS ≤ 0 時不計算。',
          style: TextStyle(color: fvMuted, fontSize: 10)),
    ]));
  }
}
