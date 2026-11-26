MODULES=('graph','finalizer','cascade')
DEMO=[(name,f'fixtures/{name}_normal.json') for name in MODULES]+[(name,f'fixtures/{name}_failure.json') for name in MODULES]+[('cascade','fixtures/path.json')]
