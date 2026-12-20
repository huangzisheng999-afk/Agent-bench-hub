(() => {
  const PAGE = 'Bench Demo · 可编辑双仪表';
  const BOARD = 'Bench Demo · Token 与上下文 [bench-demo-gauges-v1]';
  const CLOUD = 'Bench Demo · 多云三版';
  const TAG = /\[bench\.(?:(speed|context|theme|season)\.[a-z-]+|cloud\.(?:[abc]\.(behind|front)|motion\.fps))\]$/;
  const gradient = (g) => g ? {type:g.type, stops:g.stops.map(({color,offset,opacity}) =>
    ({color,offset,opacity}))} : undefined;
  penpot.ui.onMessage(({type} = {}) => {
    if (type !== 'bench-apply') return;
    try {
      const page = penpot.currentPage;
      let roots;
      if (page?.name === PAGE) {
        roots = page.findShapes({name: BOARD});
        if (roots.length !== 1) throw Error('请保留唯一的双仪表连接画板。');
      } else if (page?.name === CLOUD) {
        roots = [['a','交错穿插'], ['b','沿外侧掠过'], ['c','双云叠搭']].flatMap(([key,label]) =>
          page.findShapes({name: `多云 ${key.toUpperCase()} · ${label} [bench-cloud-${key}]`}));
        if (roots.length !== 3) throw Error('请保留 A/B/C 三版试验画板。');
        for (const [key, labels] of [['season',['多云 · 春季微冷','多云 · 春季底色']],
                                     ['theme',['晴天 · 专属暖色']]]) {
          const skin = labels.flatMap(label => page.findShapes({name: `${label} [bench-weather-${key}]`}));
          if (skin.length > 1) throw Error('同一套配色只能有一个连接画板。');
          roots.push(...skin);
        }
      } else {
        throw Error('请先打开 Bench Demo 的仪表画板。');
      }
      const layers = [];
      const visit = (shape) => {
        if (TAG.test(shape.name)) {
          const fills = (Array.isArray(shape.fills) ? shape.fills : []).map((fill) =>
            ({fillColor:fill.fillColor, fillOpacity:fill.fillOpacity,
              fillColorGradient:gradient(fill.fillColorGradient)}));
          const strokes = (Array.isArray(shape.strokes) ? shape.strokes : []).map((stroke) =>
            ({strokeColor:stroke.strokeColor,strokeWidth:stroke.strokeWidth,
              strokeColorGradient:gradient(stroke.strokeColorGradient)}));
          layers.push({name:shape.name, opacity:shape.opacity, fills, strokes,
                       characters:shape.type==='text' ? shape.characters : undefined});
        }
        for (const child of shape.children || []) visit(child);
      };
      roots.forEach(visit);
      penpot.ui.sendMessage({type:'bench-layers',layers});
    } catch (e) {
      penpot.ui.sendMessage({type:'bench-error',message:String(e.message || e)});
    }
  });
  penpot.ui.open('同步双仪表到 Bench Demo', 'http://127.0.0.1:9148/ui.html', {width:320,height:245});
})();
