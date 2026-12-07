import { superColor } from './superColor';
import { colors } from './theme';

const WHITE = '#ffffff';

describe('superColor', () => {
  it('is red when stopped', () => {
    expect(superColor({ running: false, dogs: false }, false)).toEqual({ chip: colors.superRed, icon: colors.bg });
  });
  it('is red when stopped even if the dogs flag is left over', () => {
    expect(superColor({ running: false, dogs: true }, false).chip).toBe(colors.superRed);
  });
  it('is green when running', () => {
    expect(superColor({ running: true, dogs: false }, false)).toEqual({ chip: colors.superGreen, icon: colors.bg });
  });
  it('is amber when running with the dogs out', () => {
    expect(superColor({ running: true, dogs: true }, false)).toEqual({ chip: colors.superAmber, icon: colors.bg });
  });
  it('turns the icon white while the pane is open, keeping the chip colour', () => {
    expect(superColor({ running: true, dogs: false }, true)).toEqual({ chip: colors.superGreen, icon: WHITE });
    expect(superColor({ running: true, dogs: true }, true)).toEqual({ chip: colors.superAmber, icon: WHITE });
    expect(superColor({ running: false, dogs: false }, true)).toEqual({ chip: colors.superRed, icon: WHITE });
  });
});
