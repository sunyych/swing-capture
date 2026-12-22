import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:swingcapture/features/capture/presentation/widgets/subject_window_picker.dart';
import 'package:swingcapture/platform_channels/capture_platform_channel.dart';

void main() {
  testWidgets('bounded selection supports follow, fixed and cancel', (
    tester,
  ) async {
    Offset? center;
    double? fraction;
    bool? follow;
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SizedBox(
            width: 360,
            height: 600,
            child: SubjectWindowPicker(
              select: (c, f, mode) {
                center = c;
                fraction = f;
                follow = mode;
              },
              cancel: () => center = null,
            ),
          ),
        ),
      ),
    );
    await tester.tapAt(const Offset(1, 1));
    await tester.pump();
    await tester.tap(find.text('跟随人物'));
    expect(follow, true);
    expect(center, Offset(fraction! / 2, fraction! / 2));
    await tester.dragFrom(const Offset(100, 200), const Offset(150, 40));
    await tester.pump();
    await tester.tap(find.text('固定选区'));
    expect(follow, false);
    expect(center!.dx, greaterThan(.5));
    await tester.tap(find.text('取消'));
    expect(center, isNull);
  });

  test('framing status is delivered to the capture page', () {
    final event =
        NativeCaptureEvent.fromMap({
              'type': 'Framing',
              'message': '跟随中',
              'active': true,
            })
            as NativeHighSpeedEvent;
    expect(event.payload['active'], isTrue);
    expect(event.payload['message'], '跟随中');
  });
}
