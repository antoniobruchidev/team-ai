import { keyboardBehavior } from './keyboardBehavior';

it('pads on iPhone', () => expect(keyboardBehavior('ios')).toBe('padding'));
it('leaves Android to the window', () => expect(keyboardBehavior('android')).toBeUndefined());
