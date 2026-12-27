/**
 * Бренды магазинов: строка «Бренды: …» на карточке во вкладке «Магазины».
 * Run: node --test tests/js/shop-brands.test.js
 */
'use strict';

const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const webapp = path.resolve(__dirname, '../../static/webapp');
const stalePath = path.join(webapp, 'schedule-staleness-model.js');
const modePath = path.join(webapp, 'arena-schedule-mode-model.js');
const modelPath = path.join(webapp, 'ice-tab-model.js');

function loadModel() {
  delete require.cache[require.resolve(stalePath)];
  require(stalePath);
  delete require.cache[require.resolve(modePath)];
  require(modePath);
  const resolved = require.resolve(modelPath);
  delete require.cache[resolved];
  return require(modelPath);
}

describe('бренды магазина на карточке списка', () => {
  it('показывает бренды магазина', () => {
    const { boardCardView } = loadModel();
    const v = boardCardView({ id: 1, name: 'CCMshop', venue_type: 'shop', shop_brands: ['CCM', 'Bauer', 'Graf'] });
    assert.equal(v.brands, 'Бренды: CCM, Bauer, Graf');
  });

  it('длинный список сокращает до четырёх и говорит, сколько ещё', () => {
    const { boardCardView } = loadModel();
    const v = boardCardView({
      id: 1,
      name: 'CCMshop',
      venue_type: 'shop',
      shop_brands: ['CCM', 'Bauer', 'Graf', 'Jackson', 'Edea', 'Risport'],
    });
    assert.equal(v.brands, 'Бренды: CCM, Bauer, Graf, Jackson и ещё 2');
  });

  it('магазин без брендов и не-магазин строки не получают', () => {
    const { boardCardView } = loadModel();
    assert.equal(boardCardView({ id: 2, name: 'Хет-Трик', venue_type: 'shop', shop_brands: [] }).brands, '');
    assert.equal(boardCardView({ id: 3, name: 'Мастерская', venue_type: 'shop' }).brands, '');
    assert.equal(boardCardView({ id: 4, name: 'Каток', venue_type: 'ice', shop_brands: ['CCM'] }).brands, '');
  });

  it('список рисует строку брендов и перерисовывается при её смене', () => {
    const tab = fs.readFileSync(path.join(webapp, 'ice-tab.js'), 'utf8');
    assert.match(tab, /ice-board__brands/);
    assert.match(tab, /v\.brands,/);
  });

  it('карточка магазина показывает блок «Бренды в магазине»', () => {
    const card = fs.readFileSync(path.join(webapp, 'arena-card.js'), 'utf8');
    assert.match(card, /Бренды в магазине/);
    assert.match(card, /shop_brands/);
    assert.doesNotMatch(card, /Бренды в магазине[^']*—/);
  });
});
