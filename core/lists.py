"""Server-rendered list pages: one filtered, sorted, paginated grid per call (core.grids)."""

from django.core.paginator import Page, Paginator
from django.db.models import Q
from django.http import HttpResponseBadRequest, QueryDict
from django.shortcuts import render

from core.grids import GridRequest, active_filters, shown


def return_list_params(request, form_class):
    """Only the list's filters, sorting, and pagination may travel back from a record."""
    params = QueryDict(request.GET.get("list", ""))
    allowed = {*form_class.base_fields, "page", "per_page", "sort"}
    return {key: value for key, value in params.items() if key in allowed}


def toolbar_context(form, chips, *, inline=(), more=(), placeholder=""):
    """Context for includes/grid_toolbar.html: fields by role, whether More filters is open."""
    data = form.data if form.is_bound else {}
    return {
        "inline": [form[name] for name in inline],
        "more": [form[name] for name in more],
        "more_open": bool(form.errors) or any(data.get(name) for name in more),
        "active": bool(chips) or bool(form.errors),
        "placeholder": placeholder,
    }


class PresentedPaginator(Paginator):
    """The paginator of a presented page: its counts, and no rows. The source queryset stays with
    the view that read it."""

    def __init__(self, *, count, per_page, orphans=0, allow_empty_first_page=True):
        super().__init__(
            [], per_page, orphans=orphans, allow_empty_first_page=allow_empty_first_page
        )
        self.__dict__["count"] = count  # Paginator.count is a cached property


def presented_page_of(rows, *, number, count, per_page):
    """Page `number` of a list of `count` records, `per_page` a page, showing `rows` (what the
    template gets): for a list whose records stay with their owner (list_response's page_of)."""
    return Page(list(rows), number, PresentedPaginator(count=count, per_page=per_page))


def presented_page(page, present):
    """`page` with its rows turned into what the template gets (`present(rows)`), and a paginator
    that holds only the counts, so nothing of the source queryset reaches the template."""
    source = page.paginator
    paginator = PresentedPaginator(
        count=source.count,
        per_page=source.per_page,
        orphans=source.orphans,
        allow_empty_first_page=source.allow_empty_first_page,
    )
    return Page(present(page.object_list), page.number, paginator)


def apply_filters(
    queryset, cleaned, *, search_fields=(), filter_fields=None, date_fields=(), refine=None
):
    """`queryset` narrowed by a list's valid filters (`cleaned`, its filter form's cleaned data):
    the search, the plain matches, Active, the date ranges, then `refine`. list_response applies
    them so, and so does filtered_rows for a count of the same list (a dashboard figure)."""
    if cleaned.get("q"):
        condition = Q()
        for field in search_fields:
            condition |= Q(**{f"{field}__icontains": cleaned["q"]})
        queryset = queryset.filter(condition)
    for param, field in (filter_fields or {}).items():
        if cleaned.get(param):
            queryset = queryset.filter(**{field: cleaned[param]})
    if cleaned.get("active") in {"yes", "no"}:
        queryset = queryset.filter(is_active=cleaned["active"] == "yes")
    for prefix, field in date_fields:
        for suffix, lookup in (("from", "gte"), ("to", "lte")):
            if value := cleaned.get(f"{prefix}_{suffix}"):
                queryset = queryset.filter(**{f"{field}__date__{lookup}": value})
    if refine:
        queryset = refine(queryset, cleaned)
    return queryset


def filtered_rows(queryset, params, *, form_class, **filters):
    """The rows a list shows for the filters in `params` (a dict of query-string values), before
    sorting and paging: `queryset` through `form_class` and apply_filters with the same
    `filters` the list view gives list_response. Filters that are not valid give no rows, as on
    the list. A count of these rows is the count the list shows for the same address."""
    data = QueryDict(mutable=True)
    for name, value in {"q": "", **params}.items():
        data[name] = value
    form = form_class(data)
    if not form.is_valid():
        return queryset.none()
    return apply_filters(queryset, form.cleaned_data, **filters)


def list_response(
    request,
    *,
    queryset=None,
    columns,
    default_sort,
    form_class,
    search_fields=(),
    filter_fields=None,
    date_fields=(),
    template,
    title,
    inline=(),
    more=(),
    placeholder="",
    extra=None,
    refine=None,
    present=None,
    page_of=None,
):
    """Render `template` with one page of `queryset`, filtered by `form_class` from the query
    string. `filter_fields` maps a filter field to the ORM path it must equal; `date_fields` holds
    (prefix, path) pairs for `<prefix>_from` / `<prefix>_to`; `refine(queryset, cleaned_data)`
    applies any filter that is not a plain match. An invalid filter shows no rows, never all.
    `present(rows)` turns the page's rows into what the template gets (a projection without the
    fields its readers may not see, say), keeping their order.

    `page_of(cleaned, grid)`, given instead of `queryset`, keeps the records with their owner: it
    filters, sorts and pages them itself, with the valid filters (`cleaned`, None when they are
    invalid: no rows) and the grid's sort and page (core.grids.GridRequest), and returns the page
    to show (presented_page_of: its rows already what the template gets, its paginator counts
    only). This helper then never holds the records or a query of them."""
    if (queryset is None) == (page_of is None):
        raise TypeError("Give a queryset or page_of, not both.")
    try:
        grid = GridRequest.parse(request.GET, columns, default_sort)
    except ValueError as exc:
        return HttpResponseBadRequest(str(exc))
    data = request.GET.copy()
    data["q"] = grid.query
    form = form_class(data)
    if page_of is not None:
        valid = form.is_valid()
        if valid:
            shown(request, grid)  # as below: this page size and sort may be saved
        page_obj = page_of(form.cleaned_data if valid else None, grid)
        queryset = None
    elif form.is_valid():
        queryset = apply_filters(
            queryset,
            form.cleaned_data,
            search_fields=search_fields,
            filter_fields=filter_fields,
            date_fields=date_fields,
            refine=refine,
        )
        shown(request, grid)  # applied with valid filters: this page size and sort may be saved
    else:
        queryset = queryset.none()
    chips = active_filters(request, form)
    if queryset is not None:
        page_obj = grid.page(queryset, columns)
        if present is not None:
            page_obj = presented_page(page_obj, present)
    return render(
        request,
        template,
        {
            "page_title": title,
            "page_obj": page_obj,
            "filter_form": form,
            "q": grid.query,
            "sort": grid.sort,
            "per_page": grid.per_page,
            "active_filters": chips,
            **toolbar_context(form, chips, inline=inline, more=more, placeholder=placeholder),
            **(extra or {}),
        },
    )
