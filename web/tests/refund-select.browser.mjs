import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mountApp, order, withPage } from './fixtures/browser.mjs';

for (const width of [320, 390, 1440]) {
  test(`refund order selector is consistent and keyboard accessible at ${width}px`, async () => {
    await withPage({ width, height: 844 }, async page => {
      const longName = 'QuickBite Kitchen • Indiranagar • Family Special Restaurant';
      const nextOrder = { ...order, id: 1003, restaurant: longName };
      const unexpected = await mountApp(page, { api: {
        'GET /api/orders': ({ json }) => json([order, nextOrder]),
      } });
      await page.getByRole('button', { name: 'Orders', exact: true }).click();
      await page.getByRole('button', { name: 'Request a refund for order 1004' }).click();
      const dialog = page.getByRole('dialog');
      const select = dialog.getByRole('combobox', { name: 'Order' });
      const metrics = await select.evaluate(el => {
        const css = getComputedStyle(el);
        const bounds = el.getBoundingClientRect(), panel = el.closest('.refund-dialog');
        const panelBounds = panel.getBoundingClientRect();
        return {
          native: el.tagName === 'SELECT', radius: css.borderRadius, appearance: css.appearance,
          chevron: css.backgroundImage, padding: parseFloat(css.paddingRight), height: bounds.height,
          fontSize: parseFloat(css.fontSize),
          fits: bounds.left >= panelBounds.left && bounds.right <= panelBounds.right,
          dialogFits: panel.scrollWidth <= panel.clientWidth,
        };
      });
      assert.ok(metrics.native && metrics.fits && metrics.dialogFits);
      assert.equal(metrics.radius, '32px');
      assert.equal(metrics.appearance, 'none');
      assert.ok(metrics.chevron.includes('data:image/svg+xml'));
      assert.ok(metrics.padding >= 36 && metrics.height >= 44 && metrics.fontSize >= 16);
      if (process.env.QB_REFUND_SCREENSHOTS) {
        await dialog.screenshot({ path: `${process.env.QB_REFUND_SCREENSHOTS}/refund-select-normal-${width}.png` });
      }
      await select.focus();
      assert.equal(await select.evaluate(el => el === document.activeElement), true);
      await page.keyboard.press('ArrowDown');
      assert.equal(await select.inputValue(), '1003');
      assert.equal(await select.evaluate(el => getComputedStyle(el).outlineStyle), 'solid');
      assert.equal(await select.locator('option:checked').textContent(), 'Order #1003 · ' + longName);
      assert.ok(await select.evaluate(el => el.closest('.refund-dialog').scrollWidth <= el.closest('.refund-dialog').clientWidth));
      if (process.env.QB_REFUND_SCREENSHOTS) {
        await dialog.screenshot({ path: `${process.env.QB_REFUND_SCREENSHOTS}/refund-select-${width}.png` });
      }
      await page.emulateMedia({ forcedColors: 'active' });
      assert.deepEqual(await select.evaluate(el => {
        const css = getComputedStyle(el);
        return { appearance: css.appearance, image: css.backgroundImage };
      }), { appearance: 'auto', image: 'none' });
      assert.deepEqual(unexpected, []);
    });
  });
}
