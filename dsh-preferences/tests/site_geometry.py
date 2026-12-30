"""Geometry assertions shared by isolated and read-only live page checks."""


def assert_workspace_layout(case,page,at_top=True):
    layout=page.evaluate('''() => {
      const bounds=element=>{
        if(!element)return null;
        const {left,top,right,bottom}=element.getBoundingClientRect();
        return {left,top,right,bottom};
      };
      const canvas=document.querySelector('.max-w-6xl.mx-auto');
      return {width:innerWidth,
        header:bounds(document.querySelector('.bg-card.border-primary-gradient')),
        nav:bounds(document.querySelector('.hs-workspace-nav')),
        canvas:bounds(canvas),heading:bounds(canvas?.querySelector('h1')),
        groups:[...canvas.querySelectorAll('[role=group]')].map(bounds)};
    }''')
    for name in ('header','nav','canvas','heading'):
        case.assertIsNotNone(layout[name],name)
    header,nav,canvas=map(layout.get,('header','nav','canvas'))
    case.assertAlmostEqual(header['left'],0,delta=1)
    case.assertAlmostEqual(header['top'],0,delta=1)
    case.assertAlmostEqual(header['right'],layout['width'],delta=1)
    case.assertAlmostEqual(nav['left'],0,delta=1)
    case.assertAlmostEqual(nav['top'],header['bottom'],delta=1)
    case.assertGreaterEqual(canvas['left'],nav['right']-1,'Canvas overlaps workspace navigation')
    case.assertLessEqual(canvas['right'],layout['width']+1)
    if at_top:
        for bounds in (layout['heading'],*layout['groups']):
            case.assertGreaterEqual(bounds['left'],nav['right']-1,'Heading or tabs overlap navigation')
            case.assertGreaterEqual(bounds['top'],header['bottom']-1,'Heading or tabs overlap header')
        case.assertTrue(page.locator('h1').first.evaluate('''element=>{
          const r=element.getBoundingClientRect();
          return element.contains(document.elementFromPoint(r.left+2,r.top+r.height/2));
        }'''),'Heading is covered by another element')
