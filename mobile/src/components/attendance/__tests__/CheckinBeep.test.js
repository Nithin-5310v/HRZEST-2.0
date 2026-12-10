// The hidden WebView that plays the check-in / check-out sounds.
import React from 'react';
import { render } from '@testing-library/react-native';

import CheckinBeep from '../CheckinBeep';
import { BEEP_HTML, beepScript } from '../../../utils/checkinBeep';

const mockInject = jest.fn();
const mockProps = [];
jest.mock('react-native-webview', () => {
  const ReactLib = require('react');
  const { View } = require('react-native');
  const WebView = ReactLib.forwardRef((props, ref) => {
    ReactLib.useImperativeHandle(ref, () => ({ injectJavaScript: mockInject }));
    mockProps.push(props);
    return ReactLib.createElement(View, { testID: props.testID });
  });
  return { WebView };
});

beforeEach(() => {
  mockInject.mockReset();
  mockProps.length = 0;
});

const lastProps = () => mockProps[mockProps.length - 1];

it('loads only the sound page, with sound allowed without a tap', async () => {
  await render(<CheckinBeep />);
  const props = lastProps();
  expect(props.source).toEqual({ html: BEEP_HTML });
  expect(props.mediaPlaybackRequiresUserAction).toBe(false);
  expect(props.onShouldStartLoadWithRequest({ url: 'about:blank' })).toBe(true);
  expect(props.onShouldStartLoadWithRequest({ url: 'https://example.com/' })).toBe(false);
});

it('plays the success and the failure sound on request', async () => {
  const ref = React.createRef();
  await render(<CheckinBeep ref={ref} />);
  ref.current.ok();
  ref.current.fail();
  expect(mockInject.mock.calls).toEqual([[beepScript('ok')], [beepScript('fail')]]);
});

it('never throws when the sound cannot play', async () => {
  mockInject.mockImplementation(() => { throw new Error('WebView gone'); });
  const ref = React.createRef();
  await render(<CheckinBeep ref={ref} />);
  expect(() => ref.current.ok()).not.toThrow();
  expect(() => ref.current.fail()).not.toThrow();
});
