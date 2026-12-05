-- Paper packs for disconnected stations. The dough condition is unknown at
-- booking and only witnessed when the bench opens, so the printed page carries
-- two routes. Both routes share the opening excerpt; each route has its own
-- action excerpt and a closing excerpt linked (follows) to that action.
ALTER TABLE stations ADD COLUMN offline INTEGER NOT NULL DEFAULT 0 CHECK(offline IN(0,1));
ALTER TABLE stations ADD COLUMN condition TEXT CHECK(condition IN('dry','wet'));
ALTER TABLE excerpts ADD COLUMN follows TEXT REFERENCES excerpts(code);
ALTER TABLE packs ADD COLUMN mode TEXT NOT NULL DEFAULT 'online' CHECK(mode IN('online','paper'));
CREATE TABLE paper_routes (
    pack TEXT NOT NULL REFERENCES packs(code),
    condition TEXT NOT NULL CHECK(condition IN('dry','wet')),
    phase TEXT NOT NULL CHECK(phase IN('setup','motion','cleanup')),
    excerpt TEXT NOT NULL REFERENCES excerpts(code),
    PRIMARY KEY(pack,condition,phase)
);
CREATE INDEX paper_route_excerpts ON paper_routes(pack,excerpt);
