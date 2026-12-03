-- Rebuilt every time the app starts, from data/verified/*.json and any uploaded studies.

drop view if exists study_summary, component_summary;
drop table if exists scheduled_expense, annual_total, component, study, part_rule, building_part cascade;

-- One catalog of building parts. Every study names its components its own way
-- ("Roofs, Asphalt Shingles, Phased", "Bay Club Shingle Roof - Replace"); the
-- rules below put them all under the same part so communities can be compared.
create table building_part (
    id       serial primary key,
    name     text unique not null,
    position integer not null          -- display order
);
insert into building_part (name, position) values
    ('Roofs', 1), ('Facade, siding and paint', 2), ('Structure and garages', 3),
    ('Balconies, decks and railings', 4), ('Windows and doors', 5), ('Roads and asphalt', 6),
    ('Sidewalks and concrete', 7), ('Drains and gutters', 8), ('Building systems', 9),
    ('Pool', 10), ('Grounds and landscaping', 11), ('Fences, gates and walls', 12),
    ('Lighting', 13), ('Interiors', 14), ('Other', 99);

-- Tried in order against "category name", ignoring case. The first rule that matches wins.
create table part_rule (
    position integer primary key,
    pattern  text not null,            -- PostgreSQL regular expression
    part_id  integer not null references building_part (id)
);
insert into part_rule (position, pattern, part_id)
select r.position, r.pattern, p.id
from (values
    (10,  'roof|skylight|chimney',                                   'Roofs'),
    (20,  '\ypool|\yspa\y|jacuzzi',                                  'Pool'),
    (25,  'garage/entrance|structural|parking (deck|garage|structure)|foundation', 'Structure and garages'),
    (30,  'facade|building ext(erior)?\y',                                   'Facade, siding and paint'),
    (40,  'asphalt|pavement',                                        'Roads and asphalt'),
    (50,  '\ylights?\y|light fixture|light pole',                    'Lighting'),
    (60,  'irrigation|landscap|\ytrees?\y|groundcover|\yponds?\y|playground|site furni|gazebo|bridge|mailbox|\ysign',
                                                                     'Grounds and landscaping'),
    (70,  'downspout|gutters? & spouts|catch basin|storm|drain|erosion|sump', 'Drains and gutters'),
    (80,  'hvac|heat pump|heater|elec\.|electric|plumb|water|generator|elevator|\yfans?\y|sprinkler|fire|surveillance|telephone|laundry|rfid|operator|mechanical',
                                                                     'Building systems'),
    (90,  'fenc|\ygates?\y|perimeter wall|retaining wall',           'Fences, gates and walls'),
    (100, 'balcon|\ydecks?\y|rail|stairs',                           'Balconies, decks and railings'),
    (110, 'window|door|slider',                                      'Windows and doors'),
    (120, 'concrete|conc\.|sidewalk|walkway|flatwork|curb|porch|traffic coat', 'Sidewalks and concrete'),
    (130, 'interior|carpet|floor|lobby|room|remodel|refurbish|fitness|exercise|oven|refrigerator', 'Interiors'),
    (140, 'siding|stucco|paint|cladding|exterior|sealant|caulk|\ywalls?\y', 'Facade, siding and paint')
) as r (position, pattern, part)
join building_part p on p.name = r.part;

create table study (
    id                          serial primary key,
    slug                        text unique not null,
    community_name              text not null,      -- as printed in the study
    display_name                text not null,
    city                        text not null,
    state                       text not null,
    units                       integer,
    property_type               text,
    firm                        text,
    study_type                  text,
    report_date                 date,
    fiscal_year_start           date not null,
    start_year                  integer not null,
    source_url                  text not null,
    pdf_file                    text not null,
    pdf_pages                   integer,
    uploaded                    boolean not null default false,  -- true for a study a visitor uploaded

    starting_reserve_balance    numeric(14, 2) not null,
    starting_reserve_balance_page integer,
    starting_reserve_balance_check text,

    fully_funded_balance        numeric(14, 2),      -- null when the study does not report one
    fully_funded_balance_page   integer,
    fully_funded_balance_check  text,

    percent_funded              numeric(6, 2),       -- as printed in the study
    percent_funded_page         integer,

    current_annual_contribution           numeric(14, 2),
    current_annual_contribution_page      integer,
    current_annual_contribution_check     text,
    recommended_annual_contribution       numeric(14, 2),
    recommended_annual_contribution_page  integer,
    recommended_annual_contribution_check text,
    recommended_special_assessment        numeric(14, 2),
    recommended_special_assessment_page   integer,
    recommended_special_assessment_check  text,
    inflation_rate_pct          numeric(5, 2),
    interest_rate_pct           numeric(5, 2),

    numbers_checked             integer,             -- dollar figures looked up in the PDF by pipeline/verify.py
    numbers_confirmed           integer,             -- of those, how many were found on their page
    notes                       text,
    model                       text,
    extracted_at                timestamptz,
    read_seconds                integer              -- how long the model took, for uploads
);

create table component (
    id                   serial primary key,
    study_id             integer not null references study (id) on delete cascade,
    category             text,
    name                 text not null,
    quantity             text,
    useful_life_years    numeric(6, 2),
    remaining_life_years numeric(6, 2),
    life_as_printed      text,
    first_event_year     integer,
    cost                 numeric(14, 2) not null,
    cost_low             numeric(14, 2),
    cost_high            numeric(14, 2),
    source_page          integer,
    cost_check           text,           -- found | moved | not_found
    part_id              integer references building_part (id)   -- set by the rules in part_rule
);
create index on component (study_id);
create index on component (part_id);

-- What the study itself schedules for each component in its first five years.
create table scheduled_expense (
    id           serial primary key,
    study_id     integer not null references study (id) on delete cascade,
    component_id integer not null references component (id) on delete cascade,
    year         integer not null,
    amount       numeric(14, 2) not null,
    source_page  integer,
    page_check   text
);
create index on scheduled_expense (study_id, year);

-- The study's own total line per year, kept to check our component rows add up.
create table annual_total (
    study_id       integer not null references study (id) on delete cascade,
    year           integer not null,
    amount         numeric(14, 2) not null,
    source_page    integer,
    page_check     text,
    components_sum numeric(14, 2),
    matches        boolean,
    primary key (study_id, year)
);

-- One row per community with the funding position.
--
-- "Fully funded" is the standard reserve study measure: for each component,
-- cost x (years used / useful life), added up. Work that is due now counts in
-- full. Where a study prints its own figure we show that. Where it does not,
-- we calculate it the same way from the study's component list and say so.
create view study_summary as
with calculated as (
    select
        study_id,
        count(*) as component_count,
        sum(cost) as replacement_cost,
        round(sum(case
            when remaining_life_years = 0 then cost
            when useful_life_years > 0 and remaining_life_years is not null then
                cost * least(greatest(useful_life_years - remaining_life_years, 0), useful_life_years)
                     / useful_life_years
        end), 2) as fully_funded_calc
    from component
    group by study_id
),
due as (
    select study_id, sum(amount) as due_five_years
    from scheduled_expense
    group by study_id
)
select
    s.*,
    c.component_count,
    c.replacement_cost,
    c.fully_funded_calc,
    coalesce(d.due_five_years, 0) as due_five_years,
    coalesce(s.fully_funded_balance, c.fully_funded_calc) as fully_funded_shown,
    case when s.fully_funded_balance is not null then 'reported' else 'calculated' end as fully_funded_basis,
    coalesce(
        s.percent_funded,
        100 * s.starting_reserve_balance / nullif(coalesce(s.fully_funded_balance, c.fully_funded_calc), 0)
    ) as percent_funded_shown
from study s
left join calculated c on c.study_id = s.id
left join due d on d.study_id = s.id;

-- One row per component, ready to search: its community, its building part,
-- and what the study schedules for it in its first five years.
create view component_summary as
select
    c.id,
    s.slug,
    s.display_name                              as community,
    s.uploaded,
    p.name                                      as building_part,
    c.category                                  as study_category,
    c.name                                      as component,
    c.cost,
    c.source_page,
    c.cost_check,
    c.useful_life_years,
    c.remaining_life_years,
    coalesce(c.first_event_year, s.start_year + ceil(c.remaining_life_years)::integer) as next_due_year,
    coalesce(e.due_five_years, 0)               as due_five_years
from component c
join study s on s.id = c.study_id
join building_part p on p.id = c.part_id
left join (
    select component_id, sum(amount) as due_five_years from scheduled_expense group by component_id
) e on e.component_id = c.id;
