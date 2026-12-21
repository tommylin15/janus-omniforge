// 確定性技術指標計算引擎與清爽淺色「看盤APP」風格圖表元件。
// 僅使用已發布日 K 序列；資料不足時保留 null／「資料不足」，絕不補造數值或投資建議。
import 'dart:math' as math;

import 'package:flutter/material.dart';

import 'final_charts.dart' show fvChartNumber;
import 'final_visual_common.dart';
import 'main.dart' as legacy;

const fvCleanBg = Color(0xFFF4F6F8);
const fvCleanCardBorder = Color(0xFFE6ECEF);
const fvCleanTileBg = Color(0xFFF5F7FA);
const fvCleanSubCardBg = Color(0xFFF6F8FA);
const fvMa5Color = Color(0xFF1976D2);
const fvMa20Color = Color(0xFFF57C00);
const fvMa60Color = Color(0xFF7B1FA2);
const fvMacdDifColor = Color(0xFF1976D2);
const fvMacdDeaColor = Color(0xFFF5A623);
const fvKdKColor = Color(0xFF1976D2);
const fvKdDColor = Color(0xFFF5A623);
const fvCrossGoldenColor = Color(0xFFD32F2F);
const fvCrossDeathColor = Color(0xFF2E7D32);
const fvWarmAmberBg = Color(0xFFFEF3D6);
const fvWarmAmberInk = Color(0xFF9A6700);
const fvBearBadgeBg = Color(0xFF146C43);
const fvBullBadgeBg = Color(0xFFB71C1C);

String _two(int v) => v.toString().padLeft(2, '0');

String fmtSlashDate(DateTime d) => '${d.year}/${_two(d.month)}/${_two(d.day)}';

String fmtMonthDay(DateTime d) => '${_two(d.month)}/${_two(d.day)}';

String fmtIsoMonthDay(String? raw) {
  if (raw == null || raw.trim().isEmpty) return '—';
  final dt = DateTime.tryParse(raw.trim());
  if (dt == null) return raw.trim();
  return fmtMonthDay(dt);
}

String fmtIsoSlashDate(String? raw) {
  if (raw == null || raw.trim().isEmpty) return '—';
  final dt = DateTime.tryParse(raw.trim());
  if (dt == null) return raw.trim();
  return fmtSlashDate(dt);
}

String fmtDividendSummary(Map<String, dynamic> div) {
  final cash = fvNumber(div['cash_dividend_per_share']) ?? 0;
  final stock = fvNumber(div['stock_dividend_ratio']) ?? 0;
  final parts = <String>[];
  if (cash > 0) {
    final text = cash == cash.roundToDouble()
        ? cash.toStringAsFixed(0)
        : cash.toStringAsFixed(2).replaceFirst(RegExp(r'0+$'), '').replaceFirst(RegExp(r'\.$'), '');
    parts.add('現金股利 $text 元');
  }
  if (stock > 0) {
    final perShareText = stock
        .toStringAsFixed(4)
        .replaceFirst(RegExp(r'0+$'), '')
        .replaceFirst(RegExp(r'\.$'), '');
    parts.add('股票股利 每股配 $perShareText 股');
  }
  if (parts.isEmpty) return '除權息（金額待公告）';
  return parts.join('、');
}

class StockDailyBar {
  const StockDailyBar({
    required this.day,
    required this.open,
    required this.high,
    required this.low,
    required this.close,
    this.volume,
    this.ma5,
    this.ma20,
    this.ma60,
    this.ma240,
  });

  final DateTime day;
  final double open;
  final double high;
  final double low;
  final double close;
  final double? volume;
  final double? ma5;
  final double? ma20;
  final double? ma60;
  final double? ma240;

  StockDailyBar copyWith({double? ma5, double? ma20, double? ma60, double? ma240}) =>
      StockDailyBar(
        day: day,
        open: open,
        high: high,
        low: low,
        close: close,
        volume: volume,
        ma5: ma5 ?? this.ma5,
        ma20: ma20 ?? this.ma20,
        ma60: ma60 ?? this.ma60,
        ma240: ma240 ?? this.ma240,
      );
}

class StockMacdPoint {
  const StockMacdPoint({this.dif, this.dea, this.osc, this.cross});
  final double? dif;
  final double? dea;
  final double? osc;
  final String? cross; // 'golden' | 'death' | null
}

class StockKdPoint {
  const StockKdPoint({this.k, this.d, this.cross});
  final double? k;
  final double? d;
  final String? cross; // 'golden' | 'death' | null
}

class StockReversalCondition {
  const StockReversalCondition({
    required this.dateLabel,
    required this.title,
    required this.detail,
  });
  final String dateLabel;
  final String title;
  final String detail;
}

class StockTechnicalSummary {
  const StockTechnicalSummary({
    required this.bars,
    required this.macdPoints,
    required this.kdPoints,
    required this.latestBar,
    required this.previousClose,
    required this.latestMacd,
    required this.latestKd,
    required this.ma5,
    required this.ma20,
    required this.ma60,
    required this.maAlignment,
    required this.biasMa20Pct,
    required this.biasMa60Pct,
    required this.rangeWindowDays,
    required this.high60,
    required this.high60Date,
    required this.low60,
    required this.low60Date,
    required this.rangePositionPct,
    required this.distFromHighPct,
    required this.distFromLowPct,
    required this.bullConditions,
    required this.bearConditions,
    required this.reversalLabel,
    required this.reversalTone,
    required this.macdDivergence,
    required this.overallBias,
    required this.kdZoneLabel,
    required this.kdStatusText,
    required this.macdStatusText,
  });

  final List<StockDailyBar> bars;
  final List<StockMacdPoint> macdPoints;
  final List<StockKdPoint> kdPoints;
  final StockDailyBar? latestBar;
  final double? previousClose;
  final StockMacdPoint? latestMacd;
  final StockKdPoint? latestKd;
  final double? ma5;
  final double? ma20;
  final double? ma60;
  final String? maAlignment;
  final double? biasMa20Pct;
  final double? biasMa60Pct;
  final int rangeWindowDays;
  final double? high60;
  final DateTime? high60Date;
  final double? low60;
  final DateTime? low60Date;
  final double? rangePositionPct;
  final double? distFromHighPct;
  final double? distFromLowPct;
  final List<StockReversalCondition> bullConditions;
  final List<StockReversalCondition> bearConditions;
  final String reversalLabel;
  final String reversalTone; // 'bull' | 'bear' | 'neutral'
  final String macdDivergence;
  final String? overallBias; // '偏多' | '偏空' | '中性' | null
  final String? kdZoneLabel; // 'KD超買區' | 'KD超賣區' | null
  final String? kdStatusText;
  final String? macdStatusText;
}

/// 相容 `/price-series` (`date` + `ma*`) 與 `/kline` (`trade_date`) 兩種來源；依日期升冪排序並去重。
List<StockDailyBar> parseStockBars(List<dynamic> rawRows) {
  final byDay = <String, StockDailyBar>{};
  for (final item in rawRows) {
    final row = fvMap(item);
    final rawDate = fvText(row['date'] ?? row['trade_date'], missing: '');
    if (rawDate.length < 10) continue;
    final dayKey = rawDate.substring(0, 10);
    final day = DateTime.tryParse(dayKey);
    final open = fvChartNumber(row['open']);
    final high = fvChartNumber(row['high']);
    final low = fvChartNumber(row['low']);
    final close = fvChartNumber(row['close']);
    if (day == null || open == null || high == null || low == null || close == null) continue;
    if (open <= 0 || high <= 0 || low <= 0 || close <= 0 || high < low) continue;
    byDay[dayKey] = StockDailyBar(
      day: day,
      open: open,
      high: high,
      low: low,
      close: close,
      volume: fvChartNumber(row['volume_shares']),
      ma5: fvChartNumber(row['ma5']),
      ma20: fvChartNumber(row['ma20']),
      ma60: fvChartNumber(row['ma60']),
      ma240: fvChartNumber(row['ma240']),
    );
  }
  final sortedKeys = byDay.keys.toList()..sort();
  final raw = [for (final k in sortedKeys) byDay[k]!];
  return _fillMissingMovingAverages(raw);
}

List<StockDailyBar> _fillMissingMovingAverages(List<StockDailyBar> bars) {
  double? avgAt(int index, int window) {
    if (index + 1 < window) return null;
    var sum = 0.0;
    for (var j = index + 1 - window; j <= index; j++) {
      sum += bars[j].close;
    }
    return sum / window;
  }

  return [
    for (var i = 0; i < bars.length; i++)
      bars[i].copyWith(
        ma5: bars[i].ma5 ?? avgAt(i, 5),
        ma20: bars[i].ma20 ?? avgAt(i, 20),
        ma60: bars[i].ma60 ?? avgAt(i, 60),
        ma240: bars[i].ma240 ?? avgAt(i, 240),
      ),
  ];
}

/// MACD(12,26,9)，台股看盤軟體口徑：`OSC = DIF - DEA`；索引 < 25 時回傳 null。
List<StockMacdPoint> computeStockMacd(List<StockDailyBar> bars) {
  if (bars.isEmpty) return const [];
  final out = <StockMacdPoint>[];
  double? ema12;
  double? ema26;
  double? dea;
  double? prevDif;
  double? prevDea;
  const k12 = 2.0 / 13.0;
  const k26 = 2.0 / 27.0;
  const k9 = 2.0 / 10.0;

  for (var i = 0; i < bars.length; i++) {
    final c = bars[i].close;
    ema12 = ema12 == null ? c : ema12 + k12 * (c - ema12);
    ema26 = ema26 == null ? c : ema26 + k26 * (c - ema26);
    if (i < 25) {
      out.add(const StockMacdPoint());
      continue;
    }
    final dif = ema12 - ema26;
    dea = dea == null ? dif : dea + k9 * (dif - dea);
    final osc = dif - dea;
    String? cross;
    if (prevDif != null && prevDea != null) {
      if (prevDif <= prevDea && dif > dea) {
        cross = 'golden';
      } else if (prevDif >= prevDea && dif < dea) {
        cross = 'death';
      }
    }
    out.add(StockMacdPoint(dif: dif, dea: dea, osc: osc, cross: cross));
    prevDif = dif;
    prevDea = dea;
  }
  return out;
}

/// KD(9,3,3)；索引 < 8 時回傳 null，不補造早期指標值。
List<StockKdPoint> computeStockKd(List<StockDailyBar> bars) {
  if (bars.isEmpty) return const [];
  final out = <StockKdPoint>[];
  var prevK = 50.0;
  var prevD = 50.0;
  double? lastValidK;
  double? lastValidD;

  for (var i = 0; i < bars.length; i++) {
    if (i < 8) {
      out.add(const StockKdPoint());
      continue;
    }
    var hi = bars[i - 8].high;
    var lo = bars[i - 8].low;
    for (var j = i - 7; j <= i; j++) {
      if (bars[j].high > hi) hi = bars[j].high;
      if (bars[j].low < lo) lo = bars[j].low;
    }
    final rsv = (hi - lo).abs() < 1e-9
        ? 50.0
        : ((bars[i].close - lo) / (hi - lo) * 100.0).clamp(0.0, 100.0);
    final k = (2.0 / 3.0) * prevK + (1.0 / 3.0) * rsv;
    final d = (2.0 / 3.0) * prevD + (1.0 / 3.0) * k;
    String? cross;
    if (lastValidK != null && lastValidD != null) {
      if (lastValidK <= lastValidD && k > d) {
        cross = 'golden';
      } else if (lastValidK >= lastValidD && k < d) {
        cross = 'death';
      }
    }
    out.add(StockKdPoint(k: k, d: d, cross: cross));
    prevK = k;
    prevD = d;
    lastValidK = k;
    lastValidD = d;
  }
  return out;
}

String _detectMacdDivergence(List<StockDailyBar> bars, List<StockMacdPoint> macd) {
  if (bars.length < 40) return '資料不足';
  final n = bars.length;
  final prevStart = n - 40;
  final currStart = n - 20;

  double? prevLow, prevLowDif, currLow, currLowDif;
  double? prevHigh, prevHighDif, currHigh, currHighDif;
  for (var i = prevStart; i < currStart; i++) {
    final dif = macd[i].dif;
    if (dif == null) continue;
    if (prevLow == null || bars[i].low < prevLow) {
      prevLow = bars[i].low;
      prevLowDif = dif;
    }
    if (prevHigh == null || bars[i].high > prevHigh) {
      prevHigh = bars[i].high;
      prevHighDif = dif;
    }
  }
  for (var i = currStart; i < n; i++) {
    final dif = macd[i].dif;
    if (dif == null) continue;
    if (currLow == null || bars[i].low < currLow) {
      currLow = bars[i].low;
      currLowDif = dif;
    }
    if (currHigh == null || bars[i].high > currHigh) {
      currHigh = bars[i].high;
      currHighDif = dif;
    }
  }
  if (prevLow == null || currLow == null || prevLowDif == null || currLowDif == null ||
      prevHigh == null || currHigh == null || prevHighDif == null || currHighDif == null) {
    return '資料不足';
  }
  if (currLow < prevLow && currLowDif > prevLowDif) return '疑似底背離';
  if (currHigh > prevHigh && currHighDif < prevHighDif) return '疑似頂背離';
  return '無明顯背離';
}

StockTechnicalSummary computeStockTechnicalSummary(List<StockDailyBar> rawBars) {
  final bars = _fillMissingMovingAverages(rawBars);
  final macd = computeStockMacd(bars);
  final kd = computeStockKd(bars);

  if (bars.isEmpty) {
    return const StockTechnicalSummary(
      bars: [],
      macdPoints: [],
      kdPoints: [],
      latestBar: null,
      previousClose: null,
      latestMacd: null,
      latestKd: null,
      ma5: null,
      ma20: null,
      ma60: null,
      maAlignment: null,
      biasMa20Pct: null,
      biasMa60Pct: null,
      rangeWindowDays: 0,
      high60: null,
      high60Date: null,
      low60: null,
      low60Date: null,
      rangePositionPct: null,
      distFromHighPct: null,
      distFromLowPct: null,
      bullConditions: [],
      bearConditions: [],
      reversalLabel: '無明顯反轉信號',
      reversalTone: 'neutral',
      macdDivergence: '資料不足',
      overallBias: null,
      kdZoneLabel: null,
      kdStatusText: null,
      macdStatusText: null,
    );
  }

  final latest = bars.last;
  final prevClose = bars.length >= 2 ? bars[bars.length - 2].close : null;
  final latestMacd = macd.last;
  final latestKd = kd.last;
  final ma5 = latest.ma5;
  final ma20 = latest.ma20;
  final ma60 = latest.ma60;

  String? maAlignment;
  if (ma5 != null && ma20 != null && ma60 != null) {
    if (ma5 > ma20 && ma20 > ma60) {
      maAlignment = '多頭排列';
    } else if (ma5 < ma20 && ma20 < ma60) {
      maAlignment = '空頭排列';
    } else {
      maAlignment = '均線糾結';
    }
  }

  final biasMa20 = ma20 != null && ma20 > 0 ? (latest.close - ma20) / ma20 * 100 : null;
  final biasMa60 = ma60 != null && ma60 > 0 ? (latest.close - ma60) / ma60 * 100 : null;

  final windowStart = math.max(0, bars.length - 60);
  final windowBars = bars.sublist(windowStart);
  var hiBar = windowBars.first;
  var loBar = windowBars.first;
  for (final b in windowBars) {
    if (b.high > hiBar.high) hiBar = b;
    if (b.low < loBar.low) loBar = b;
  }
  final span = hiBar.high - loBar.low;
  final rangePos = span > 0 ? ((latest.close - loBar.low) / span * 100).clamp(0.0, 100.0) : null;
  final distHigh = hiBar.high > 0 ? (latest.close - hiBar.high) / hiBar.high * 100 : null;
  final distLow = loBar.low > 0 ? (latest.close - loBar.low) / loBar.low * 100 : null;

  // 近 5 個交易日反轉條件（由新至舊列出）
  final bull = <StockReversalCondition>[];
  final bear = <StockReversalCondition>[];
  final seenBull = <String>{};
  final seenBear = <String>{};
  final recentStart = math.max(1, bars.length - 5);

  for (var i = bars.length - 1; i >= recentStart; i--) {
    final b = bars[i];
    final prev = bars[i - 1];
    final dLabel = fmtMonthDay(b.day);
    final m = macd[i];
    final k = kd[i];

    if (m.cross == 'golden' && m.dif != null && seenBull.add('macd_cross')) {
      bull.add(StockReversalCondition(
        dateLabel: dLabel,
        title: 'MACD 黃金交叉',
        detail: 'DIF 上穿訊號線（${m.dif! >= 0 ? '零軸上方' : '零軸下方'}）',
      ));
    }
    if (m.cross == 'death' && m.dif != null && seenBear.add('macd_cross')) {
      bear.add(StockReversalCondition(
        dateLabel: dLabel,
        title: 'MACD 死亡交叉',
        detail: 'DIF 下穿訊號線（${m.dif! >= 0 ? '零軸上方' : '零軸下方'}）',
      ));
    }
    if (k.cross == 'golden' && k.k != null && k.k! <= 50 && seenBull.add('kd_cross')) {
      bull.add(StockReversalCondition(
        dateLabel: dLabel,
        title: 'KD 低檔黃金交叉',
        detail: 'K 上穿 D（K=${k.k!.toStringAsFixed(1)}）',
      ));
    }
    if (k.cross == 'death' && k.k != null && k.k! >= 50 && seenBear.add('kd_cross')) {
      bear.add(StockReversalCondition(
        dateLabel: dLabel,
        title: 'KD 高檔死亡交叉',
        detail: 'K 下穿 D（K=${k.k!.toStringAsFixed(1)}）',
      ));
    }
    if (b.ma20 != null && prev.ma20 != null) {
      if (prev.close <= prev.ma20! && b.close > b.ma20! && seenBull.add('close_ma20')) {
        bull.add(StockReversalCondition(
          dateLabel: dLabel,
          title: '收盤站上 MA20',
          detail: '收 ${b.close.toStringAsFixed(2)} > MA20 ${b.ma20!.toStringAsFixed(2)}',
        ));
      }
      if (prev.close >= prev.ma20! && b.close < b.ma20! && seenBear.add('close_ma20')) {
        bear.add(StockReversalCondition(
          dateLabel: dLabel,
          title: '收盤跌破 MA20',
          detail: '收 ${b.close.toStringAsFixed(2)} < MA20 ${b.ma20!.toStringAsFixed(2)}',
        ));
      }
    }
    if (b.ma5 != null && b.ma20 != null && prev.ma5 != null && prev.ma20 != null) {
      if (prev.ma5! <= prev.ma20! && b.ma5! > b.ma20! && seenBull.add('ma5_ma20')) {
        bull.add(StockReversalCondition(
          dateLabel: dLabel,
          title: 'MA5 上穿 MA20',
          detail: '短期均線轉強（MA5 ${b.ma5!.toStringAsFixed(2)}）',
        ));
      }
      if (prev.ma5! >= prev.ma20! && b.ma5! < b.ma20! && seenBear.add('ma5_ma20')) {
        bear.add(StockReversalCondition(
          dateLabel: dLabel,
          title: 'MA5 下穿 MA20',
          detail: '短期均線轉弱（MA5 ${b.ma5!.toStringAsFixed(2)}）',
        ));
      }
    }
    if (i >= 2) {
      final o0 = macd[i].osc;
      final o1 = macd[i - 1].osc;
      final o2 = macd[i - 2].osc;
      if (o0 != null && o1 != null && o2 != null) {
        if (o2 < 0 && o1 < 0 && o1 > o2 && o0 > o1 && seenBull.add('macd_shrink')) {
          bull.add(StockReversalCondition(
            dateLabel: dLabel,
            title: o0 >= 0 ? 'MACD 柱狀翻正' : 'MACD 負柱連 3 日收斂',
            detail: 'OSC ${o2.toStringAsFixed(2)} → ${o0.toStringAsFixed(2)}',
          ));
        }
        if (o2 > 0 && o1 > 0 && o1 < o2 && o0 < o1 && seenBear.add('macd_shrink')) {
          bear.add(StockReversalCondition(
            dateLabel: dLabel,
            title: o0 <= 0 ? 'MACD 柱狀翻負' : 'MACD 正柱連 3 日收斂',
            detail: 'OSC ${o2.toStringAsFixed(2)} → ${o0.toStringAsFixed(2)}',
          ));
        }
      }
    }
    final prevK = kd[i - 1].k;
    if (k.k != null && prevK != null) {
      if (prevK <= 20 && k.k! > prevK && seenBull.add('kd_turn')) {
        bull.add(StockReversalCondition(
          dateLabel: dLabel,
          title: 'KD 超賣區回升',
          detail: 'K ${prevK.toStringAsFixed(1)} → ${k.k!.toStringAsFixed(1)}',
        ));
      }
      if (prevK >= 80 && k.k! < prevK && seenBear.add('kd_turn')) {
        bear.add(StockReversalCondition(
          dateLabel: dLabel,
          title: 'KD 超買區回落',
          detail: 'K ${prevK.toStringAsFixed(1)} → ${k.k!.toStringAsFixed(1)}',
        ));
      }
    }
  }

  final String reversalLabel;
  final String reversalTone;
  if (bull.length >= 2 && bull.length > bear.length) {
    reversalLabel = '多頭反轉信號';
    reversalTone = 'bull';
  } else if (bear.length >= 2 && bear.length > bull.length) {
    reversalLabel = '空頭反轉信號';
    reversalTone = 'bear';
  } else if (bull.length == 1 && bear.isEmpty) {
    reversalLabel = '多頭初步跡象';
    reversalTone = 'bull';
  } else if (bear.length == 1 && bull.isEmpty) {
    reversalLabel = '空頭初步跡象';
    reversalTone = 'bear';
  } else {
    reversalLabel = '無明顯反轉信號';
    reversalTone = 'neutral';
  }

  String? kdZoneLabel;
  String? kdStatusText;
  if (latestKd.k != null && latestKd.d != null) {
    final kVal = latestKd.k!;
    final dVal = latestKd.d!;
    final zoneSuffix = kVal >= 80
        ? '（高檔）'
        : kVal <= 20
            ? '（低檔）'
            : '';
    if (kVal >= 80) kdZoneLabel = 'KD超買區';
    if (kVal <= 20) kdZoneLabel = 'KD超賣區';
    kdStatusText = kVal > dVal
        ? '偏多$zoneSuffix'
        : kVal < dVal
            ? '偏空$zoneSuffix'
            : '中性$zoneSuffix';
  }

  String? macdStatusText;
  if (latestMacd.osc != null) {
    macdStatusText = latestMacd.osc! > 0
        ? '偏多'
        : latestMacd.osc! < 0
            ? '偏空'
            : '中性';
  }

  var voteSum = 0;
  var voteCount = 0;
  if (latestMacd.osc != null) {
    voteCount++;
    if (latestMacd.osc! > 0) voteSum++;
    if (latestMacd.osc! < 0) voteSum--;
  }
  if (latestKd.k != null && latestKd.d != null) {
    voteCount++;
    if (latestKd.k! > latestKd.d!) voteSum++;
    if (latestKd.k! < latestKd.d!) voteSum--;
  }
  if (ma20 != null) {
    voteCount++;
    if (latest.close > ma20) voteSum++;
    if (latest.close < ma20) voteSum--;
  }
  final String? overallBias = voteCount < 2
      ? null
      : voteSum >= 2
          ? '偏多'
          : voteSum <= -2
              ? '偏空'
              : '中性';

  return StockTechnicalSummary(
    bars: bars,
    macdPoints: macd,
    kdPoints: kd,
    latestBar: latest,
    previousClose: prevClose,
    latestMacd: latestMacd,
    latestKd: latestKd,
    ma5: ma5,
    ma20: ma20,
    ma60: ma60,
    maAlignment: maAlignment,
    biasMa20Pct: biasMa20,
    biasMa60Pct: biasMa60,
    rangeWindowDays: windowBars.length,
    high60: hiBar.high,
    high60Date: hiBar.day,
    low60: loBar.low,
    low60Date: loBar.day,
    rangePositionPct: rangePos,
    distFromHighPct: distHigh,
    distFromLowPct: distLow,
    bullConditions: bull,
    bearConditions: bear,
    reversalLabel: reversalLabel,
    reversalTone: reversalTone,
    macdDivergence: _detectMacdDivergence(bars, macd),
    overallBias: overallBias,
    kdZoneLabel: kdZoneLabel,
    kdStatusText: kdStatusText,
    macdStatusText: macdStatusText,
  );
}

/// 60日價位區間水平進度條（資料不足 60 日時誠實標示實際日數）。
class FvRange60Bar extends StatelessWidget {
  const FvRange60Bar({required this.summary, super.key});

  final StockTechnicalSummary summary;

  @override
  Widget build(BuildContext context) {
    final lo = summary.low60;
    final hi = summary.high60;
    final pos = summary.rangePositionPct;
    if (lo == null || hi == null || summary.rangeWindowDays < 2) {
      return const SizedBox.shrink();
    }
    final labelDays = summary.rangeWindowDays >= 60 ? '60日' : '近${summary.rangeWindowDays}日';
    final fraction = pos == null ? 0.5 : (pos / 100).clamp(0.0, 1.0);
    final dotColor = fraction >= 0.5 ? fvGain : fvLoss;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Expanded(
              child: FittedBox(
                fit: BoxFit.scaleDown,
                alignment: Alignment.centerLeft,
                child: Text(
                  '$labelDays最低  ${legacy.accountingNumber(lo, decimals: 2)}',
                  style: const TextStyle(color: fvLoss, fontSize: 12, fontWeight: FontWeight.w700),
                ),
              ),
            ),
            const SizedBox(width: 8),
            Expanded(
              child: FittedBox(
                fit: BoxFit.scaleDown,
                alignment: Alignment.centerRight,
                child: Text(
                  '$labelDays最高  ${legacy.accountingNumber(hi, decimals: 2)}',
                  style: const TextStyle(color: fvGain, fontSize: 12, fontWeight: FontWeight.w700),
                ),
              ),
            ),
          ],
        ),
        const SizedBox(height: 6),
        SizedBox(
          height: 14,
          child: LayoutBuilder(
            builder: (context, constraints) {
              final w = constraints.maxWidth;
              final x = (w - 12).clamp(0.0, w) * fraction;
              return Stack(
                alignment: Alignment.centerLeft,
                children: [
                  Container(
                    height: 5,
                    decoration: BoxDecoration(
                      color: const Color(0xFFE5EAEE),
                      borderRadius: BorderRadius.circular(999),
                    ),
                  ),
                  FractionallySizedBox(
                    widthFactor: fraction,
                    child: Container(
                      height: 5,
                      decoration: BoxDecoration(
                        color: dotColor.withValues(alpha: 0.45),
                        borderRadius: BorderRadius.circular(999),
                      ),
                    ),
                  ),
                  Positioned(
                    left: x,
                    child: Container(
                      width: 12,
                      height: 12,
                      decoration: BoxDecoration(
                        color: dotColor,
                        shape: BoxShape.circle,
                        border: Border.all(color: Colors.white, width: 2),
                        boxShadow: const [
                          BoxShadow(color: Color(0x22000000), blurRadius: 3, offset: Offset(0, 1)),
                        ],
                      ),
                    ),
                  ),
                ],
              );
            },
          ),
        ),
      ],
    );
  }
}

/// 單一清爽白卡整合：K線柱狀圖 + MA5/20/60 + MACD(12,26,9) + KD(9,3,3)。
class FvCleanTechnicalCard extends StatefulWidget {
  const FvCleanTechnicalCard({
    required this.bars,
    required this.period,
    required this.windowBars,
    required this.onPeriodChanged,
    required this.onWindowChanged,
    this.onExpand,
    this.periodLoading = false,
    this.periodError = false,
    this.onRetryPeriod,
    super.key,
  });

  final List<StockDailyBar> bars;
  final String period; // 'day' | 'week' | 'month'
  final int windowBars;
  final ValueChanged<String> onPeriodChanged;
  final ValueChanged<int> onWindowChanged;
  final VoidCallback? onExpand;
  final bool periodLoading;
  final bool periodError;
  final VoidCallback? onRetryPeriod;

  @override
  State<FvCleanTechnicalCard> createState() => _FvCleanTechnicalCardState();
}

class _FvCleanTechnicalCardState extends State<FvCleanTechnicalCard> {
  int? _selectedIndex;

  @override
  void didUpdateWidget(covariant FvCleanTechnicalCard oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.period != widget.period ||
        oldWidget.windowBars != widget.windowBars ||
        oldWidget.bars.length != widget.bars.length) {
      _selectedIndex = null;
    }
  }

  Widget _legendItem(Color color, String label, {bool line = false, bool dot = false}) => Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (dot)
            Container(
              width: 7,
              height: 7,
              decoration: BoxDecoration(color: color, shape: BoxShape.circle),
            )
          else
            Container(
              width: line ? 10 : 7,
              height: line ? 2 : 7,
              color: color,
            ),
          const SizedBox(width: 3),
          Text(label, style: TextStyle(color: line || dot ? color : fvMuted, fontSize: 10.5)),
        ],
      );

  @override
  Widget build(BuildContext context) {
    final unitName = const {'day': '日', 'week': '週', 'month': '月'}[widget.period] ?? '日';
    final allBars = widget.bars;
    final macdAll = computeStockMacd(allBars);
    final kdAll = computeStockKd(allBars);
    final start = math.max(0, allBars.length - widget.windowBars);
    final visible = allBars.isEmpty ? const <StockDailyBar>[] : allBars.sublist(start);
    final visibleMacd = macdAll.isEmpty ? const <StockMacdPoint>[] : macdAll.sublist(start);
    final visibleKd = kdAll.isEmpty ? const <StockKdPoint>[] : kdAll.sublist(start);

    final activeIdx = visible.isEmpty
        ? null
        : (_selectedIndex == null ? visible.length - 1 : _selectedIndex!.clamp(0, visible.length - 1));
    final activeBar = activeIdx == null ? null : visible[activeIdx];
    final prevBar = (activeIdx != null && start + activeIdx > 0)
        ? allBars[start + activeIdx - 1]
        : null;
    final delta = (activeBar != null && prevBar != null) ? activeBar.close - prevBar.close : null;
    final deltaPct = (delta != null && prevBar != null && prevBar.close > 0)
        ? delta / prevBar.close * 100
        : null;

    void pickAt(double dx, double totalWidth) {
      if (visible.isEmpty) return;
      final plotW = math.max(1.0, totalWidth - 46.0);
      final frac = ((dx - 4.0) / plotW).clamp(0.0, 1.0);
      final idx = (frac * visible.length).floor().clamp(0, visible.length - 1);
      if (idx != _selectedIndex) {
        setState(() => _selectedIndex = idx);
      }
    }

    return Container(
      margin: const EdgeInsets.only(bottom: 10),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(18),
        border: Border.all(color: fvCleanCardBorder),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 6,
            alignment: WrapAlignment.spaceBetween,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Text(
                'K線柱狀圖・移動平均線（近${visible.isEmpty ? widget.windowBars : visible.length}$unitName）',
                style: const TextStyle(color: fvInk, fontSize: 15, fontWeight: FontWeight.w800),
              ),
              Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  for (final entry in const {'day': '日K', 'week': '週K', 'month': '月K'}.entries)
                    Padding(
                      padding: const EdgeInsets.only(right: 4),
                      child: ChoiceChip(
                        key: Key('stock-period-${entry.key}'),
                        label: Text(entry.value, style: const TextStyle(fontSize: 11.5)),
                        visualDensity: VisualDensity.compact,
                        materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
                        selected: widget.period == entry.key,
                        onSelected: (_) => widget.onPeriodChanged(entry.key),
                      ),
                    ),
                  if (widget.onExpand != null && visible.isNotEmpty)
                    IconButton(
                      key: const Key('stock-chart-expand'),
                      tooltip: '放大圖表',
                      visualDensity: VisualDensity.compact,
                      onPressed: widget.onExpand,
                      icon: const Icon(Icons.open_in_full, size: 18, color: fvTeal),
                    ),
                ],
              ),
            ],
          ),
          const SizedBox(height: 6),
          Wrap(
            spacing: 6,
            runSpacing: 4,
            children: [
              for (final w in const [20, 60, 120, 240])
                ChoiceChip(
                  key: Key('stock-window-$w'),
                  label: Text('近$w$unitName', style: const TextStyle(fontSize: 11)),
                  visualDensity: VisualDensity.compact,
                  materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
                  selected: widget.windowBars == w,
                  onSelected: (_) => widget.onWindowChanged(w),
                ),
            ],
          ),
          if (widget.periodLoading && visible.isEmpty) ...[
            const SizedBox(height: 12),
            const Text('K 線載入中…', style: TextStyle(color: fvMuted, fontSize: 12)),
          ] else if (widget.periodError && visible.isEmpty) ...[
            const SizedBox(height: 12),
            Row(
              children: [
                const Expanded(child: Text('K 線暫時無法使用', style: TextStyle(color: fvMuted, fontSize: 12))),
                if (widget.onRetryPeriod != null)
                  TextButton(onPressed: widget.onRetryPeriod, child: const Text('重試 K 線')),
              ],
            ),
          ] else if (visible.isEmpty) ...[
            const SizedBox(height: 12),
            const Text('尚無可繪製的正式行情，不顯示示意圖', style: TextStyle(color: fvMuted, fontSize: 12)),
          ] else ...[
            const SizedBox(height: 8),
            if (activeBar != null)
              Wrap(
                spacing: 8,
                runSpacing: 2,
                children: [
                  Text(
                    '${fmtSlashDate(activeBar.day)}${_selectedIndex == null ? '（最新）' : ''}',
                    style: const TextStyle(color: fvInk, fontSize: 12, fontWeight: FontWeight.w700),
                  ),
                  Text('開 ${legacy.accountingNumber(activeBar.open, decimals: activeBar.open >= 1000 ? 0 : 2)}',
                      style: const TextStyle(color: fvInk, fontSize: 12)),
                  Text('高 ${legacy.accountingNumber(activeBar.high, decimals: activeBar.high >= 1000 ? 0 : 2)}',
                      style: const TextStyle(color: fvGain, fontSize: 12)),
                  Text('低 ${legacy.accountingNumber(activeBar.low, decimals: activeBar.low >= 1000 ? 0 : 2)}',
                      style: const TextStyle(color: fvLoss, fontSize: 12)),
                  Text('收 ${legacy.accountingNumber(activeBar.close, decimals: activeBar.close >= 1000 ? 0 : 2)}',
                      style: const TextStyle(color: fvInk, fontSize: 12, fontWeight: FontWeight.w700)),
                  if (delta != null && deltaPct != null)
                    Text(
                      '${delta > 0 ? '+' : ''}${delta.toStringAsFixed(delta.abs() >= 100 ? 0 : 2)} '
                      '(${deltaPct > 0 ? '+' : ''}${deltaPct.toStringAsFixed(2)}%)',
                      style: TextStyle(color: fvSignedColor(delta), fontSize: 12, fontWeight: FontWeight.w700),
                    ),
                ],
              ),
            const SizedBox(height: 6),
            LayoutBuilder(
              builder: (context, bounds) => GestureDetector(
                onTapDown: (d) => pickAt(d.localPosition.dx, bounds.maxWidth),
                onHorizontalDragUpdate: (d) => pickAt(d.localPosition.dx, bounds.maxWidth),
                child: SizedBox(
                  height: 195,
                  width: double.infinity,
                  child: CustomPaint(
                    key: const Key('fv-clean-kline-chart'),
                    painter: _CleanCandlePainter(visible, activeIdx),
                  ),
                ),
              ),
            ),
            const SizedBox(height: 5),
            Wrap(
              spacing: 10,
              runSpacing: 3,
              children: [
                _legendItem(fvGain, '紅柱 收盤≥開盤'),
                _legendItem(fvLoss, '綠柱 收盤<開盤'),
                _legendItem(fvMa5Color, 'MA5', line: true),
                _legendItem(fvMa20Color, 'MA20', line: true),
                _legendItem(fvMa60Color, 'MA60', line: true),
              ],
            ),
            const SizedBox(height: 3),
            const Text(
              '點圖上的柱子，看那一天的開盤、最高、最低、收盤價。未還原除權息。',
              style: TextStyle(color: fvMuted, fontSize: 10.5),
            ),
            if (visibleMacd.any((m) => m.osc != null)) ...[
              const SizedBox(height: 14),
              const Text(
                'MACD (12,26,9)',
                style: TextStyle(color: fvInk, fontSize: 13.5, fontWeight: FontWeight.w800),
              ),
              const SizedBox(height: 4),
              SizedBox(
                height: 82,
                width: double.infinity,
                child: CustomPaint(
                  key: const Key('fv-clean-macd-chart'),
                  painter: _CleanMacdPainter(visibleMacd, activeIdx),
                ),
              ),
              const SizedBox(height: 4),
              Wrap(
                spacing: 10,
                runSpacing: 3,
                children: [
                  _legendItem(fvMacdDifColor, 'DIF', line: true),
                  _legendItem(fvMacdDeaColor, 'MACD', line: true),
                  _legendItem(fvMuted, '柱狀圖'),
                  _legendItem(fvCrossGoldenColor, '黃金交叉', dot: true),
                  _legendItem(fvCrossDeathColor, '死亡交叉', dot: true),
                ],
              ),
            ] else ...[
              const SizedBox(height: 10),
              const Text('MACD (12,26,9)：歷史資料不足，暫不繪製',
                  style: TextStyle(color: fvMuted, fontSize: 11.5)),
            ],
            if (visibleKd.any((k) => k.k != null)) ...[
              const SizedBox(height: 14),
              const Text(
                'KD (9,3,3)',
                style: TextStyle(color: fvInk, fontSize: 13.5, fontWeight: FontWeight.w800),
              ),
              const SizedBox(height: 4),
              SizedBox(
                height: 82,
                width: double.infinity,
                child: CustomPaint(
                  key: const Key('fv-clean-kd-chart'),
                  painter: _CleanKdPainter(visibleKd, activeIdx),
                ),
              ),
              const SizedBox(height: 4),
              Wrap(
                spacing: 10,
                runSpacing: 3,
                children: [
                  _legendItem(fvKdKColor, 'K值', line: true),
                  _legendItem(fvKdDColor, 'D值', line: true),
                  const Text('80以上高檔區／20以下超賣區', style: TextStyle(color: fvMuted, fontSize: 10.5)),
                  _legendItem(fvCrossGoldenColor, '黃金交叉', dot: true),
                  _legendItem(fvCrossDeathColor, '死亡交叉', dot: true),
                ],
              ),
            ] else ...[
              const SizedBox(height: 10),
              const Text('KD (9,3,3)：歷史資料不足，暫不繪製',
                  style: TextStyle(color: fvMuted, fontSize: 11.5)),
            ],
          ],
        ],
      ),
    );
  }
}

void _drawChartText(Canvas canvas, String text, Offset anchor, {bool alignRight = false, Color color = fvMuted}) {
  final tp = TextPainter(
    text: TextSpan(text: text, style: TextStyle(color: color, fontSize: 9.5)),
    textDirection: TextDirection.ltr,
  )..layout();
  final dx = alignRight ? anchor.dx - tp.width : anchor.dx;
  tp.paint(canvas, Offset(dx, anchor.dy - tp.height / 2));
}

class _CleanCandlePainter extends CustomPainter {
  _CleanCandlePainter(this.bars, this.selectedIndex);

  final List<StockDailyBar> bars;
  final int? selectedIndex;

  @override
  void paint(Canvas canvas, Size size) {
    if (bars.isEmpty) return;
    const left = 4.0;
    const right = 44.0;
    const top = 6.0;
    const bottom = 14.0;
    final width = math.max(1.0, size.width - left - right);
    final height = math.max(20.0, size.height - top - bottom);

    var hi = bars.first.high;
    var lo = bars.first.low;
    for (final b in bars) {
      hi = math.max(hi, b.high);
      lo = math.min(lo, b.low);
      for (final ma in [b.ma5, b.ma20, b.ma60]) {
        if (ma != null) {
          hi = math.max(hi, ma);
          lo = math.min(lo, ma);
        }
      }
    }
    if ((hi - lo).abs() < 1e-6) {
      hi += 1;
      lo -= 1;
    }
    final pad = (hi - lo) * 0.06;
    hi += pad;
    lo -= pad;
    double y(double v) => top + (hi - v) / (hi - lo) * height;

    final grid = Paint()
      ..color = const Color(0xFFE7ECF0)
      ..strokeWidth = 0.8;
    for (var i = 0; i <= 3; i++) {
      final v = lo + (hi - lo) * i / 3;
      final gy = y(v);
      canvas.drawLine(Offset(left, gy), Offset(left + width, gy), grid);
      _drawChartText(canvas, v.toStringAsFixed(v >= 1000 ? 0 : 1), Offset(left + width + 4, gy));
    }

    final step = width / bars.length;
    final bodyW = math.min(8.0, math.max(1.4, step * 0.62));

    if (selectedIndex != null && selectedIndex! >= 0 && selectedIndex! < bars.length) {
      final sx = left + step * (selectedIndex! + 0.5);
      canvas.drawLine(
        Offset(sx, top),
        Offset(sx, top + height),
        Paint()..color = fvMuted.withValues(alpha: 0.25)..strokeWidth = 1,
      );
    }

    for (var i = 0; i < bars.length; i++) {
      final b = bars[i];
      final x = left + step * (i + 0.5);
      final color = b.close >= b.open ? fvGain : fvLoss;
      canvas.drawLine(Offset(x, y(b.high)), Offset(x, y(b.low)), Paint()..color = color..strokeWidth = 1.0);
      final bodyTop = math.min(y(b.open), y(b.close));
      final bodyBot = math.max(y(b.open), y(b.close));
      canvas.drawRect(
        Rect.fromLTRB(x - bodyW / 2, bodyTop, x + bodyW / 2, math.max(bodyBot, bodyTop + 1.0)),
        Paint()..color = color,
      );
    }

    void drawMa(double? Function(StockDailyBar) pick, Color color) {
      final path = Path();
      var started = false;
      for (var i = 0; i < bars.length; i++) {
        final v = pick(bars[i]);
        if (v == null) {
          started = false;
          continue;
        }
        final pt = Offset(left + step * (i + 0.5), y(v));
        if (started) {
          path.lineTo(pt.dx, pt.dy);
        } else {
          path.moveTo(pt.dx, pt.dy);
          started = true;
        }
      }
      canvas.drawPath(
        path,
        Paint()
          ..color = color
          ..strokeWidth = 1.35
          ..style = PaintingStyle.stroke
          ..strokeCap = StrokeCap.round,
      );
    }

    drawMa((b) => b.ma60, fvMa60Color);
    drawMa((b) => b.ma20, fvMa20Color);
    drawMa((b) => b.ma5, fvMa5Color);

    _drawChartText(canvas, fmtMonthDay(bars.first.day), Offset(left, size.height - 6));
    _drawChartText(canvas, fmtMonthDay(bars.last.day), Offset(left + width, size.height - 6), alignRight: true);
  }

  @override
  bool shouldRepaint(covariant _CleanCandlePainter old) =>
      old.bars != bars || old.selectedIndex != selectedIndex;
}

class _CleanMacdPainter extends CustomPainter {
  _CleanMacdPainter(this.points, this.selectedIndex);

  final List<StockMacdPoint> points;
  final int? selectedIndex;

  @override
  void paint(Canvas canvas, Size size) {
    if (points.isEmpty) return;
    const left = 4.0;
    const right = 44.0;
    const top = 6.0;
    const bottom = 6.0;
    final width = math.max(1.0, size.width - left - right);
    final height = math.max(16.0, size.height - top - bottom);

    final vals = <double>[];
    for (final p in points) {
      if (p.dif != null) vals.add(p.dif!);
      if (p.dea != null) vals.add(p.dea!);
      if (p.osc != null) vals.add(p.osc!);
    }
    if (vals.isEmpty) return;
    final absMax = math.max(vals.map((v) => v.abs()).reduce(math.max), 0.01) * 1.1;
    double y(double v) => top + (absMax - v) / (2 * absMax) * height;
    final zeroY = y(0);

    canvas.drawLine(
      Offset(left, zeroY),
      Offset(left + width, zeroY),
      Paint()..color = const Color(0xFFD0D7DE)..strokeWidth = 0.8,
    );
    _drawChartText(canvas, absMax.toStringAsFixed(0), Offset(left + width + 4, top + 2));
    _drawChartText(canvas, '0', Offset(left + width + 4, zeroY));

    final step = width / points.length;
    final barW = math.min(6.0, math.max(1.2, step * 0.55));
    if (selectedIndex != null && selectedIndex! >= 0 && selectedIndex! < points.length) {
      final sx = left + step * (selectedIndex! + 0.5);
      canvas.drawLine(Offset(sx, top), Offset(sx, top + height),
          Paint()..color = fvMuted.withValues(alpha: 0.22)..strokeWidth = 1);
    }

    final difPath = Path();
    final deaPath = Path();
    var started = false;
    for (var i = 0; i < points.length; i++) {
      final p = points[i];
      final x = left + step * (i + 0.5);
      if (p.osc != null) {
        canvas.drawRect(
          Rect.fromLTRB(
            x - barW / 2,
            math.min(y(p.osc!), zeroY),
            x + barW / 2,
            math.max(y(p.osc!), zeroY),
          ),
          Paint()..color = (p.osc! >= 0 ? fvGain : fvLoss).withValues(alpha: 0.65),
        );
      }
      if (p.dif != null && p.dea != null) {
        if (!started) {
          difPath.moveTo(x, y(p.dif!));
          deaPath.moveTo(x, y(p.dea!));
          started = true;
        } else {
          difPath.lineTo(x, y(p.dif!));
          deaPath.lineTo(x, y(p.dea!));
        }
      }
    }
    canvas.drawPath(difPath, Paint()..color = fvMacdDifColor..strokeWidth = 1.25..style = PaintingStyle.stroke);
    canvas.drawPath(deaPath, Paint()..color = fvMacdDeaColor..strokeWidth = 1.25..style = PaintingStyle.stroke);

    for (var i = 0; i < points.length; i++) {
      final p = points[i];
      if (p.cross == null || p.dif == null) continue;
      final pt = Offset(left + step * (i + 0.5), y(p.dif!));
      canvas.drawCircle(
        pt,
        2.6,
        Paint()..color = p.cross == 'golden' ? fvCrossGoldenColor : fvCrossDeathColor,
      );
    }
  }

  @override
  bool shouldRepaint(covariant _CleanMacdPainter old) =>
      old.points != points || old.selectedIndex != selectedIndex;
}

class _CleanKdPainter extends CustomPainter {
  _CleanKdPainter(this.points, this.selectedIndex);

  final List<StockKdPoint> points;
  final int? selectedIndex;

  @override
  void paint(Canvas canvas, Size size) {
    if (points.isEmpty) return;
    const left = 4.0;
    const right = 44.0;
    const top = 4.0;
    const bottom = 4.0;
    final width = math.max(1.0, size.width - left - right);
    final height = math.max(16.0, size.height - top - bottom);
    double y(double v) => top + (100.0 - v.clamp(0.0, 100.0)) / 100.0 * height;

    // 80 以上高檔淡紅帶、20 以下低檔淡綠帶
    canvas.drawRect(
      Rect.fromLTRB(left, y(100), left + width, y(80)),
      Paint()..color = fvGain.withValues(alpha: 0.08),
    );
    canvas.drawRect(
      Rect.fromLTRB(left, y(20), left + width, y(0)),
      Paint()..color = fvLoss.withValues(alpha: 0.08),
    );
    final linePaint = Paint()..color = const Color(0xFFDCE3E8)..strokeWidth = 0.7;
    for (final ref in const [80.0, 50.0, 20.0]) {
      canvas.drawLine(Offset(left, y(ref)), Offset(left + width, y(ref)), linePaint);
    }
    _drawChartText(canvas, '80', Offset(left + width + 4, y(80)));
    _drawChartText(canvas, '20', Offset(left + width + 4, y(20)));

    final step = width / points.length;
    if (selectedIndex != null && selectedIndex! >= 0 && selectedIndex! < points.length) {
      final sx = left + step * (selectedIndex! + 0.5);
      canvas.drawLine(Offset(sx, top), Offset(sx, top + height),
          Paint()..color = fvMuted.withValues(alpha: 0.22)..strokeWidth = 1);
    }

    final kPath = Path();
    final dPath = Path();
    var started = false;
    for (var i = 0; i < points.length; i++) {
      final p = points[i];
      if (p.k == null || p.d == null) continue;
      final x = left + step * (i + 0.5);
      if (!started) {
        kPath.moveTo(x, y(p.k!));
        dPath.moveTo(x, y(p.d!));
        started = true;
      } else {
        kPath.lineTo(x, y(p.k!));
        dPath.lineTo(x, y(p.d!));
      }
    }
    canvas.drawPath(kPath, Paint()..color = fvKdKColor..strokeWidth = 1.3..style = PaintingStyle.stroke);
    canvas.drawPath(dPath, Paint()..color = fvKdDColor..strokeWidth = 1.3..style = PaintingStyle.stroke);

    for (var i = 0; i < points.length; i++) {
      final p = points[i];
      if (p.cross == null || p.k == null) continue;
      final pt = Offset(left + step * (i + 0.5), y(p.k!));
      canvas.drawCircle(
        pt,
        2.6,
        Paint()..color = p.cross == 'golden' ? fvCrossGoldenColor : fvCrossDeathColor,
      );
    }
  }

  @override
  bool shouldRepaint(covariant _CleanKdPainter old) =>
      old.points != points || old.selectedIndex != selectedIndex;
}

/// 柔灰內卡：反轉信號與多空條件清單（對齊附圖 7）。
class FvReversalSignalCard extends StatelessWidget {
  const FvReversalSignalCard({required this.summary, super.key});

  final StockTechnicalSummary summary;

  @override
  Widget build(BuildContext context) {
    final toneColor = switch (summary.reversalTone) {
      'bull' => fvGain,
      'bear' => fvLoss,
      _ => fvMuted,
    };
    final prefixIcon = switch (summary.reversalTone) {
      'bull' => '▲ ',
      'bear' => '▼ ',
      _ => '',
    };
    return Container(
      key: const Key('stock-reversal-card'),
      margin: const EdgeInsets.only(bottom: 10),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: fvCleanSubCardBg,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: fvCleanCardBorder),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Wrap(
            spacing: 6,
            runSpacing: 4,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              const Text('反轉信號：', style: TextStyle(color: fvInk, fontSize: 15, fontWeight: FontWeight.w800)),
              Text(
                '$prefixIcon${summary.reversalLabel}',
                style: TextStyle(color: toneColor, fontSize: 15, fontWeight: FontWeight.w800),
              ),
              Text(
                '多頭條件 ${summary.bullConditions.length} 項・空頭條件 ${summary.bearConditions.length} 項（近5個交易日）',
                style: const TextStyle(color: fvMuted, fontSize: 12),
              ),
            ],
          ),
          const SizedBox(height: 10),
          const Text('▲ 多頭反轉條件', style: TextStyle(color: fvGain, fontSize: 13, fontWeight: FontWeight.w800)),
          const SizedBox(height: 4),
          if (summary.bullConditions.isEmpty)
            const Text('目前未出現', style: TextStyle(color: fvMuted, fontSize: 13))
          else
            for (final c in summary.bullConditions)
              Padding(
                padding: const EdgeInsets.only(bottom: 3),
                child: Text('• ${c.dateLabel} ${c.title}：${c.detail}',
                    style: const TextStyle(color: fvInk, fontSize: 13, height: 1.35)),
              ),
          const SizedBox(height: 10),
          const Text('▼ 空頭反轉條件', style: TextStyle(color: fvLoss, fontSize: 13, fontWeight: FontWeight.w800)),
          const SizedBox(height: 4),
          if (summary.bearConditions.isEmpty)
            const Text('目前未出現', style: TextStyle(color: fvMuted, fontSize: 13))
          else
            for (final c in summary.bearConditions)
              Padding(
                padding: const EdgeInsets.only(bottom: 3),
                child: Text('• ${c.dateLabel} ${c.title}：${c.detail}',
                    style: const TextStyle(color: fvInk, fontSize: 13, height: 1.35)),
              ),
          const SizedBox(height: 10),
          const Text(
            '判斷方式：近 5 個交易日內的 MACD 黃金／死亡交叉、KD 低檔黃金交叉／高檔死亡交叉、站上／跌破 MA20 或 MA5 與 MA20 交叉、MACD 柱狀圖連續收斂、KD 超賣回升／超買回落。2 項以上且多於對方才標為反轉信號，1 項標為初步跡象。這只是技術指標狀態的整理，不是買賣建議，反轉信號也可能失敗，不能保證獲利。',
            style: TextStyle(color: fvMuted, fontSize: 11, height: 1.45),
          ),
        ],
      ),
    );
  }
}

/// 柔灰內卡：均線・60日區間・除息依據（對齊附圖 4）。
class FvTechnicalBasisCard extends StatelessWidget {
  const FvTechnicalBasisCard({
    required this.summary,
    this.nextDividend,
    this.previousDividend,
    super.key,
  });

  final StockTechnicalSummary summary;
  final Map<String, dynamic>? nextDividend;
  final Map<String, dynamic>? previousDividend;

  String _signedPct(double? v) {
    if (v == null || !v.isFinite) return '—';
    return '${v > 0 ? '+' : ''}${v.toStringAsFixed(1)}%';
  }

  Widget _bullet(String text) => Padding(
        padding: const EdgeInsets.only(bottom: 5),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('• ', style: TextStyle(color: fvInk, fontSize: 13, fontWeight: FontWeight.w700)),
            Expanded(child: Text(text, style: const TextStyle(color: fvInk, fontSize: 13, height: 1.4))),
          ],
        ),
      );

  @override
  Widget build(BuildContext context) {
    final b = summary.latestBar;
    final labelDays = summary.rangeWindowDays >= 60 ? '60日' : '近${summary.rangeWindowDays}日';
    final kdLine = summary.latestKd?.k == null
        ? 'KD：資料不足'
        : summary.kdZoneLabel != null
            ? '${summary.kdZoneLabel}：K=${summary.latestKd!.k!.toStringAsFixed(1)}（${summary.latestKd!.k! <= 20 ? '≤20' : '≥80'}）'
            : 'KD(9,3,3)：K=${summary.latestKd!.k!.toStringAsFixed(1)}、D=${summary.latestKd!.d!.toStringAsFixed(1)}';
    final dividendText = nextDividend != null
        ? '下次除息 ${fmtIsoSlashDate(fvText(nextDividend!['ex_date'], missing: ''))}，${fmtDividendSummary(nextDividend!)}'
            '${previousDividend != null ? '（前次除息 ${fmtIsoSlashDate(fvText(previousDividend!['ex_date'], missing: ''))}，${fmtDividendSummary(previousDividend!)}）' : ''}'
        : previousDividend != null
            ? '前次除息 ${fmtIsoSlashDate(fvText(previousDividend!['ex_date'], missing: ''))}，${fmtDividendSummary(previousDividend!)}'
            : '除息依據：尚無已公告除權息資料';

    return Container(
      key: const Key('stock-basis-card'),
      margin: const EdgeInsets.only(bottom: 10),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: fvCleanSubCardBg,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: fvCleanCardBorder),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            '均線・$labelDays區間・除息依據',
            style: const TextStyle(color: fvInk, fontSize: 15, fontWeight: FontWeight.w800),
          ),
          const SizedBox(height: 8),
          if (b != null)
            _bullet(
              '最新 K 棒（${fmtSlashDate(b.day)}）：開盤 ${legacy.accountingNumber(b.open, decimals: 2)} '
              '最高 ${legacy.accountingNumber(b.high, decimals: 2)} '
              '最低 ${legacy.accountingNumber(b.low, decimals: 2)} '
              '收盤 ${legacy.accountingNumber(b.close, decimals: 2)}',
            ),
          _bullet(
            '移動平均線：MA5 ${summary.ma5 == null ? '資料不足' : legacy.accountingNumber(summary.ma5, decimals: 2)}  '
            'MA20 ${summary.ma20 == null ? '資料不足' : legacy.accountingNumber(summary.ma20, decimals: 2)}  '
            'MA60 ${summary.ma60 == null ? '資料不足' : legacy.accountingNumber(summary.ma60, decimals: 2)}'
            '${summary.maAlignment != null ? '（${summary.maAlignment}）' : ''}',
          ),
          if (summary.biasMa20Pct != null)
            _bullet('現價距 MA20 乖離 ${_signedPct(summary.biasMa20Pct)}'),
          if (summary.biasMa60Pct != null)
            _bullet('現價距 MA60 乖離 ${_signedPct(summary.biasMa60Pct)}'),
          if (summary.high60 != null && summary.high60Date != null)
            _bullet(
              '$labelDays最高價 ${legacy.accountingNumber(summary.high60, decimals: 2)}'
              '（${fmtSlashDate(summary.high60Date!)}），現價距高點 ${_signedPct(summary.distFromHighPct)}',
            ),
          if (summary.low60 != null && summary.low60Date != null)
            _bullet(
              '$labelDays最低價 ${legacy.accountingNumber(summary.low60, decimals: 2)}'
              '（${fmtSlashDate(summary.low60Date!)}），現價距低點 ${_signedPct(summary.distFromLowPct)}',
            ),
          if (summary.rangePositionPct != null)
            _bullet('現價位於$labelDays區間的 ${summary.rangePositionPct!.toStringAsFixed(0)}% 位置（0%=最低、100%=最高）'),
          _bullet(kdLine),
          _bullet('MACD背離：${summary.macdDivergence}'),
          _bullet(
            '反轉信號：${summary.reversalLabel}（多頭條件 ${summary.bullConditions.length} 項、空頭條件 ${summary.bearConditions.length} 項，近 5 個交易日內判斷）',
          ),
          _bullet(dividendText),
          const SizedBox(height: 6),
          const Text(
            '移動平均線（MA5/MA20/MA60）與區間高低價都是過去價格的統計位置，不是買賣建議，也不能保證獲利或反彈。除息日以證交所／櫃買中心除權除息公告為準，金額待公告者以實際公告為準。',
            style: TextStyle(color: fvMuted, fontSize: 11, height: 1.45),
          ),
        ],
      ),
    );
  }
}
