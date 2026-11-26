MODULES=('graph','finalizer','cascade')
DEMO_MODULES=MODULES
MODULES=(*MODULES,'watch')
DEMO=[(name,f'fixtures/{name}_normal.json') for name in DEMO_MODULES]+[(name,f'fixtures/{name}_failure.json') for name in DEMO_MODULES]+[('cascade','fixtures/path.json')]
