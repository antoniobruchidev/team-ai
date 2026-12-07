import { colors } from './theme';

test('the three super-operator state colours differ', () => {
  expect(new Set([colors.superGreen, colors.superAmber, colors.superRed]).size).toBe(3);
});
