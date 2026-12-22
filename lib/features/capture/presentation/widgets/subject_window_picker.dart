import 'package:flutter/material.dart';

class SubjectWindowPicker extends StatefulWidget {
  const SubjectWindowPicker({
    super.key,
    required this.cancel,
    required this.select,
  });

  final VoidCallback cancel;
  final void Function(Offset center, double fraction, bool follow) select;

  @override
  State<SubjectWindowPicker> createState() => _SubjectWindowPickerState();
}

class _SubjectWindowPickerState extends State<SubjectWindowPicker> {
  Offset center = const Offset(.5, .5);
  double fraction = .65;

  @override
  Widget build(BuildContext context) => LayoutBuilder(
    builder: (context, box) {
      final w = box.maxWidth;
      final h = box.maxHeight;
      final edge = fraction / 2;
      final bounded = Offset(
        center.dx.clamp(edge, 1 - edge),
        center.dy.clamp(edge, 1 - edge),
      );
      void place(Offset p) =>
          setState(() => center = Offset(p.dx / w, p.dy / h));
      return Stack(
        fit: StackFit.expand,
        children: [
          GestureDetector(
            behavior: HitTestBehavior.opaque,
            onTapDown: (d) => place(d.localPosition),
            onPanUpdate: (d) => place(d.localPosition),
          ),
          Positioned.fromRect(
            rect: Rect.fromCenter(
              center: Offset(w * bounded.dx, h * bounded.dy),
              width: w * fraction,
              height: h * fraction,
            ),
            child: IgnorePointer(
              child: DecoratedBox(
                decoration: BoxDecoration(
                  border: Border.all(color: Colors.amber, width: 2),
                  color: Colors.amber.withValues(alpha: .08),
                ),
                child: const Center(
                  child: Icon(Icons.add, color: Colors.amber),
                ),
              ),
            ),
          ),
          Positioned(
            left: 8,
            right: 8,
            bottom: 8,
            child: Material(
              color: Colors.black87,
              borderRadius: BorderRadius.circular(16),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  const SizedBox(height: 10),
                  const Text(
                    '点按或拖动对准躯干，给挥棒留出空间',
                    style: TextStyle(color: Colors.white),
                  ),
                  Row(
                    children: [
                      Expanded(
                        child: Slider(
                          value: fraction,
                          min: .35,
                          max: .95,
                          divisions: 12,
                          onChanged: (v) => setState(() => fraction = v),
                        ),
                      ),
                      Text(
                        '${(fraction * 100).round()}%  ',
                        style: const TextStyle(color: Colors.amber),
                      ),
                    ],
                  ),
                  Wrap(
                    children: [
                      TextButton(
                        onPressed: widget.cancel,
                        child: const Text('取消'),
                      ),
                      TextButton(
                        onPressed: () =>
                            widget.select(bounded, fraction, false),
                        child: const Text('固定选区'),
                      ),
                      FilledButton(
                        onPressed: () => widget.select(bounded, fraction, true),
                        child: const Text('跟随人物'),
                      ),
                    ],
                  ),
                  const SizedBox(height: 8),
                ],
              ),
            ),
          ),
        ],
      );
    },
  );
}
